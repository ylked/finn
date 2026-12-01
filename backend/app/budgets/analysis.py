"""Planned vs actual for a budget, with statistics and forecasts. Reads the books, changes nothing.

Actuals are the books' own figures (as in the income statement): what was posted on the account, and
on its sub-accounts for a group, up to today, in the account's natural sign.

Forecast of the end of the period, per account and in total. Monthly amounts over the last 12 complete
months are taken as independent draws of mean m and standard deviation s; for the r months left
(fractional), the rest of the period is expected at m·r with standard deviation s·√r. That gives the
expected end, an 80 % range and the probability of an unfavourable end (spending over the plan, income
under it), from the normal approximation. The run rate (actual so far, extrapolated over the period)
is given beside it. Accounts with a short history get wide ranges or none: ``active_months`` says how
many months of history had any amount.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session

from ..accounting import balances, natural
from ..models import Account, Budget, JournalLine, Ledger, Transaction
from . import plan
from .plan import ZERO, Span

HISTORY_MONTHS = 12
MONTH_DAYS = 365.2425 / 12
Z80 = 1.2816  # 80 % two-sided
CENT = Decimal("0.01")


def _q(v: Decimal | float) -> Decimal:
    return Decimal(str(v)).quantize(CENT)


def _span(ln) -> Span:
    return Span(ln.amount, ln.frequency, ln.start_date, ln.end_date)


class _Books:
    """The ledger's accounts and their monthly amounts (natural sign) over a window."""

    def __init__(self, db: Session, ledger: Ledger, start: dt.date, end: dt.date):
        self.accounts = {a.id: a for a in db.scalars(select(Account).where(Account.ledger_id == ledger.id))}
        self.children: dict[int, list[int]] = defaultdict(list)
        for a in self.accounts.values():
            if a.parent_id is not None:
                self.children[a.parent_id].append(a.id)
        y, m = extract("year", Transaction.date), extract("month", Transaction.date)
        rows = db.execute(
            select(JournalLine.account_id, y, m, func.sum(JournalLine.amount))
            .join(Transaction, Transaction.id == JournalLine.transaction_id)
            .where(JournalLine.ledger_id == ledger.id, Transaction.date.between(start, end))
            .group_by(JournalLine.account_id, y, m)).all()
        self.monthly: dict[int, dict[dt.date, Decimal]] = defaultdict(dict)
        for aid, yy, mm, s in rows:
            a = self.accounts[aid]
            if a.type in ("expense", "income"):
                self.monthly[aid][dt.date(int(yy), int(mm), 1)] = natural(Decimal(s), a.type)

    def subtree(self, aid: int) -> list[int]:
        out, todo = [], [aid]
        while todo:
            x = todo.pop()
            out.append(x)
            todo.extend(self.children.get(x, ()))
        return out

    def month(self, ids: list[int], m: dt.date) -> Decimal:
        return sum((self.monthly[i].get(m, ZERO) for i in ids if i in self.monthly), ZERO)

    def series(self, ids: list[int], ms: list[dt.date]) -> list[Decimal]:
        return [self.month(ids, m) for m in ms]


def _stats(values: list[Decimal]) -> dict:
    v = [float(x) for x in values]
    return {
        "mean": _q(statistics.fmean(v)) if v else ZERO,
        "median": _q(statistics.median(v)) if v else ZERO,
        "sd": _q(statistics.stdev(v)) if len(v) > 1 else ZERO,
        "active_months": sum(1 for x in v if x),
        "months": len(v),
    }


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _forecast(actual: Decimal, planned: Decimal, stats: dict, months_left: float, elapsed: int, days: int,
              income: bool) -> dict:
    mean, sd = float(stats["mean"]), float(stats["sd"])
    expected = float(actual) + mean * months_left
    spread = sd * math.sqrt(months_left)
    gap = float(planned) - expected  # room left in the plan, at the expected end
    if spread > 0:
        p_over = 1 - _phi(gap / spread)
    else:
        p_over = 1.0 if gap < 0 else 0.0
    return {
        "expected": _q(expected),
        "low": _q(max(float(actual), expected - Z80 * spread)),
        "high": _q(expected + Z80 * spread),
        "run_rate": _q(float(actual) * days / elapsed) if elapsed > 0 else None,
        # spending over the plan, or income under it
        "p_unfavourable": round(1 - p_over if income else p_over, 3),
    }


def _status(actual: Decimal, planned: Decimal, p: float, income: bool) -> str:
    if income:
        if actual >= planned:
            return "reached"
    elif actual > planned:
        return "over"
    return "risk" if p >= 0.5 else "watch" if p >= 0.2 else "ok"


def _brief(a: Account) -> dict:
    return {"id": a.id, "code": a.code, "name": a.name, "type": a.type, "kind": a.kind, "is_group": a.is_group}


def line_out(ln) -> dict:
    return {"id": ln.id, "account_id": ln.account_id, "label": ln.label, "amount": ln.amount,
            "frequency": ln.frequency, "start": ln.start_date, "end": ln.end_date,
            "total": _q(plan.total(_span(ln)))}


def analyse(db: Session, ledger: Ledger, b: Budget, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    as_of = min(max(today, b.start_date - plan.DAY), b.end_date)  # actuals up to this day
    days = (b.end_date - b.start_date).days + 1
    elapsed = max(0, (as_of - b.start_date).days + 1)
    months_left = (b.end_date - as_of).days / MONTH_DAYS
    this_month = plan.month_start(today)
    history = plan.months(plan.add_years(this_month, -1), this_month - plan.DAY)
    budget_months = plan.months(b.start_date, b.end_date)
    books = _Books(db, ledger, min(history[0], b.start_date), max(plan.month_end(history[-1]), as_of))

    # exact totals to date (monthly sums would cut at month ends), and the same days a year earlier
    raw_now = balances(db, ledger.id, start=b.start_date, end=as_of) if elapsed else {}
    raw_last = balances(db, ledger.id, start=plan.add_years(b.start_date, -1),
                        end=plan.add_years(as_of, -1)) if elapsed else {}

    def to_date(raw: dict, ids: list[int]) -> Decimal:
        return sum((natural(raw.get(i, ZERO), books.accounts[i].type) for i in ids), ZERO)

    by_account: dict[int, list] = defaultdict(list)
    for ln in b.lines:
        by_account[ln.account_id].append(ln)

    out: dict = {"budget": budget_out(b), "today": today, "as_of": as_of, "elapsed_days": elapsed, "days": days,
                 "months": [m.isoformat()[:7] for m in budget_months], "history_from": history[0],
                 "history_to": history[-1]}
    for typ, income in (("expense", False), ("income", True)):
        rows, covered = [], set()
        for aid, lines in by_account.items():
            acc = books.accounts[aid]
            if acc.type != typ:
                continue
            ids = books.subtree(aid)
            covered.update(ids)
            spans = [_span(ln) for ln in lines]
            planned = sum((plan.total(s) for s in spans), ZERO)
            planned_now = sum((plan.planned(s, b.start_date, as_of) for s in spans), ZERO)
            actual = to_date(raw_now, ids)
            stats = _stats(books.series(ids, history))
            fc = _forecast(actual, planned, stats, months_left, elapsed, days, income)
            rows.append({
                "account": _brief(acc),
                "lines": [line_out(ln) for ln in lines],
                "planned": _q(planned), "planned_to_date": _q(planned_now), "actual": _q(actual),
                "variance": _q(actual - planned_now),
                "consumed": round(float(actual / planned), 3) if planned else None,
                "last_year": _q(to_date(raw_last, ids)),
                "months": [{"month": m.isoformat()[:7],
                            "planned": _q(sum((plan.planned(s, m, plan.month_end(m)) for s in spans), ZERO)),
                            "actual": _q(books.month(ids, m)) if m <= as_of else None} for m in budget_months],
                "stats": stats, "forecast": fc,
                "status": _status(actual, planned, fc["p_unfavourable"], income),
            })
        rows.sort(key=lambda r: r["account"]["code"])

        all_ids = [i for i, a in books.accounts.items() if a.type == typ]
        unbudgeted = []
        for i in all_ids:
            v = to_date(raw_now, [i])
            if i not in covered and v:
                unbudgeted.append({"account": _brief(books.accounts[i]), "actual": _q(v)})
        unbudgeted.sort(key=lambda r: -abs(r["actual"]))

        planned = sum((r["planned"] for r in rows), ZERO)
        actual = to_date(raw_now, all_ids)
        stats = _stats(books.series(all_ids, history))
        fc = _forecast(actual, planned, stats, months_left, elapsed, days, income)
        out[typ] = {
            "rows": rows, "unbudgeted": unbudgeted,
            "total": {
                "planned": planned, "planned_to_date": sum((r["planned_to_date"] for r in rows), ZERO),
                "actual": _q(actual), "budgeted_actual": sum((r["actual"] for r in rows), ZERO),
                "unbudgeted": sum((r["actual"] for r in unbudgeted), ZERO),
                "last_year": _q(to_date(raw_last, all_ids)),
                "stats": stats, "forecast": fc,
                "status": _status(actual, planned, fc["p_unfavourable"], income),
            },
            "cumulative": _cumulative(b, rows, books, all_ids, budget_months, as_of, stats),
        }
    return out


def _cumulative(b: Budget, rows: list[dict], books: _Books, ids: list[int], ms: list[dt.date], as_of: dt.date,
                stats: dict) -> list[dict]:
    """Per month: planned and actual so far (cumulative), then the forecast with its 80 % range."""
    planned = actual = ZERO
    out = []
    mean, sd = float(stats["mean"]), float(stats["sd"])
    for i, m in enumerate(ms):
        end = min(plan.month_end(m), b.end_date)
        planned += sum((r["months"][i]["planned"] for r in rows), ZERO)
        point = {"month": m.isoformat()[:7], "planned": _q(planned), "actual": None, "expected": None,
                 "low": None, "high": None}
        if m <= as_of:
            actual += books.month(ids, m)
            point["actual"] = _q(actual)
        if end >= as_of:  # from the current month on
            k = max(0.0, (end - as_of).days / MONTH_DAYS)
            base = float(actual)
            point["expected"] = _q(base + mean * k)
            point["low"] = _q(max(base, base + mean * k - Z80 * sd * math.sqrt(k)))
            point["high"] = _q(base + mean * k + Z80 * sd * math.sqrt(k))
        out.append(point)
    # the forecast leaves from the last month known in full, so it reads as a continuation
    first = next((i for i, p in enumerate(out) if p["expected"] is not None), None)
    if first:
        prev = out[first - 1]
        prev["expected"] = prev["low"] = prev["high"] = prev["actual"]
    return out


def budget_out(b: Budget) -> dict:
    return {"id": b.id, "name": b.name, "start": b.start_date, "end": b.end_date, "notes": b.notes,
            "lines": len(b.lines)}


def suggestions(db: Session, ledger: Ledger, b: Budget, today: dt.date | None = None) -> list[dict]:
    """Lines proposed from the last 12 complete months, for the accounts the budget does not plan yet."""
    this_month = plan.month_start(today or dt.date.today())
    history = plan.months(plan.add_years(this_month, -1), this_month - plan.DAY)
    books = _Books(db, ledger, history[0], plan.month_end(history[-1]))
    taken: set[int] = set()
    for ln in b.lines:
        taken.update(books.subtree(ln.account_id))
        a = books.accounts[ln.account_id]
        while a.parent_id is not None:  # its groups too: planning one would count it twice
            taken.add(a.parent_id)
            a = books.accounts[a.parent_id]
    out = []
    for aid, a in sorted(books.accounts.items(), key=lambda x: x[1].code):
        if a.is_group or a.id in taken or a.type not in ("expense", "income") or aid not in books.monthly:
            continue
        for s in plan.suggest({m: books.month([aid], m) for m in history}, b.start_date, b.end_date):
            out.append({"account": _brief(a), "frequency": s.frequency, "amount": s.amount, "start": s.start,
                        "end": s.end, "seen": s.seen})
    return out
