"""Reconciliation workspace: statements by month, one account's statement vs books for a period,
the account register with running balances, closing reconciled periods, and entry history / undo.

Dates: statement lines are dated by their booking date, entries by their own date (as in
``checks.reconciliation``); a statement line and its entry may differ by a few days.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..accounting import get_setting
from ..auth import Ctx, ctx, writer
from ..books import statement
from ..books.statement import kept_file, standalone as _standalone
from ..checks import _gaps, in_transit, reconciliation, transit_total
from ..db import get_db
from ..history import can_undo, undo
from ..models import Account, BankEntry, ImportBatch, JournalLine, Transaction, TransactionEvent

router = APIRouter(prefix="/api", tags=["reconcile"])
ZERO = Decimal(0)


def _account(db: Session, c: Ctx, account_id: int) -> Account:
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != c.ledger.id:
        raise HTTPException(404, "Account not found")
    return acc


def _sign(acc: Account) -> int:
    """Shown amounts follow the account's natural side (a card debt grows positive)."""
    return 1 if acc.type in ("asset", "expense") else -1


def _month_bounds(month: str) -> tuple[dt.date, dt.date]:
    y, m = (int(x) for x in month.split("-"))
    start = dt.date(y, m, 1)
    end = (dt.date(y + (m == 12), m % 12 + 1, 1)) - dt.timedelta(days=1)
    return start, end


def _tx_brief(tx: Transaction, acc_id: int) -> dict:
    return {
        "id": tx.id, "date": tx.date, "description": tx.description, "counterparty": tx.counterparty,
        "state": tx.state, "source": tx.source, "off_statement": tx.off_statement,
        "accounts": [f"{x.account.code} {x.account.name}" for x in tx.lines if x.account_id != acc_id],
        "receipts": len(tx.receipts),
    }


def _batches(db: Session, acc: Account) -> list[ImportBatch]:
    return list(db.scalars(select(ImportBatch).where(ImportBatch.account_id == acc.id)))


def _covered(batches: list[ImportBatch], start: dt.date, end: dt.date) -> dt.date | None:
    """Last date of [start, end] that the statements cover without interruption from ``start``."""
    spans = sorted((b.from_date, b.to_date) for b in batches if b.from_date and b.to_date and b.to_date >= start
                   and b.from_date <= end)
    reach = start - dt.timedelta(days=1)
    for f, t in spans:
        if f > reach + dt.timedelta(days=4):  # weekends and holidays have no daily statement
            break
        reach = max(reach, t)
    return min(reach, end) if reach >= start else None


def _month_covered(batches: list[ImportBatch], has_balance: bool, gaps: list[dict], start: dt.date,
                   stop: dt.date) -> dt.date | None:
    """Up to which date [start, stop] is covered. With balances, statements only exist on days with
    movements: coverage is broken only by a balance that does not follow (a gap)."""
    if not has_balance:
        return _covered(batches, start, stop)
    hole = min((g["after"] for g in gaps if g["before"] >= start and g["after"] <= stop), default=None)
    if hole is not None:
        return hole if hole >= start else None
    return stop


# ----------------------------------------------------------------------------- statements by month
@router.get("/accounts/{account_id}/statements")
def statements(account_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Each month the statements of this account cover: coverage, lines, what is left to do, agreement."""
    acc = _account(db, c, account_id)
    batches = _batches(db, acc)
    if not batches:
        return {"account_id": acc.id, "months": [], "reconciled_until": acc.reconciled_until}
    first = min(b.from_date for b in batches if b.from_date)
    last = max(b.to_date for b in batches if b.to_date)
    sign = _sign(acc)
    has_balance = any(b.closing_balance is not None for b in batches)

    entries = db.execute(
        select(BankEntry.booking_date, BankEntry.amount, JournalLine.id)
        .outerjoin(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
        .where(BankEntry.account_id == acc.id)
    ).all()
    transit = in_transit(db, c.ledger, acc)
    unbacked = db.execute(
        select(Transaction.date, JournalLine.id)
        .join(Transaction)
        .where(JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None),
               Transaction.source != "opening", Transaction.off_statement.is_(False))
    ).all()
    gaps = _gaps(batches)

    months = []
    cur = first.replace(day=1)
    while cur <= last:
        start, end = _month_bounds(f"{cur:%Y-%m}")
        in_month = [e for e in entries if start <= e.booking_date <= end]
        stop = min(end, last)
        rec = reconciliation(db, acc, stop)
        prev = reconciliation(db, acc, start - dt.timedelta(days=1))
        covered = _month_covered(batches, has_balance, gaps, max(start, first), stop)
        moving = transit_total(acc, transit, stop)
        diff = rec["ledger_balance"] - moving - rec["statement_balance"]
        months.append({
            "month": f"{cur:%Y-%m}", "start": start, "end": end,
            "covered_until": covered, "complete": covered is not None and covered >= stop,
            "lines": len(in_month),
            "money_in": sign * sum((e.amount for e in in_month if e.amount > 0), ZERO),
            "money_out": sign * sum((e.amount for e in in_month if e.amount < 0), ZERO),
            "unbooked": sum(1 for e in in_month if e.id is None),
            "unbacked": sum(1 for d, i in unbacked if max(start, first) <= d <= stop and i not in transit),
            "in_transit": moving,
            "opening": prev["statement_balance"] if has_balance else None,
            "closing": rec["statement_balance"] if has_balance else None,
            "books": rec["ledger_balance"],
            "difference": diff if has_balance else None,
            "gaps": [g for g in gaps if start <= g["before"] <= end or start <= g["after"] <= end],
            "files": [{"id": b.id, "filename": b.filename, "from_date": b.from_date, "to_date": b.to_date,
                       "lines": b.entries_total} for b in batches
                      if b.from_date and b.to_date and b.from_date <= end and b.to_date >= start],
            "reconciled": bool(acc.reconciled_until and acc.reconciled_until >= stop),
        })
        cur = (end + dt.timedelta(days=1))
    months.reverse()
    return {"account_id": acc.id, "has_balance": has_balance, "first_date": first, "last_date": last,
            "reconciled_until": acc.reconciled_until, "months": months}


@router.get("/imports/{batch_id}/entries")
def batch_entries(batch_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """The lines of one imported file, with what each was booked as."""
    b = db.get(ImportBatch, batch_id)
    if b is None or b.ledger_id != c.ledger.id:
        raise HTTPException(404, "Import not found")
    rows = db.scalars(
        select(BankEntry).where(BankEntry.batch_id == b.id)
        .options(selectinload(BankEntry.line).selectinload(JournalLine.transaction))
        .order_by(BankEntry.booking_date, BankEntry.id)
    ).all()
    sign = _sign(b.account)
    return {
        "id": b.id, "filename": b.filename, "kind": b.kind, "account_id": b.account_id,
        "account": f"{b.account.code} {b.account.name}", "from_date": b.from_date, "to_date": b.to_date,
        "opening_balance": b.opening_balance, "closing_balance": b.closing_balance, "created_at": b.created_at,
        "has_file": kept_file(c.ledger.id, b.file_sha256) is not None,
        "entries": [{"id": e.id, "date": e.booking_date, "amount": sign * e.amount, "description": e.description,
                     "counterparty": e.counterparty,
                     "transaction": _tx_brief(e.line.transaction, b.account_id) if e.line else None}
                    for e in rows],
    }


# ----------------------------------------------------------------------------- reconciliation for a period
def _candidates_for_line(db: Session, acc: Account, ln: JournalLine, tol: int) -> list[dict]:
    tx = ln.transaction
    if tx.source == "opening":
        return []  # an opening balance is not a statement movement
    rows = db.scalars(
        select(BankEntry)
        .where(BankEntry.account_id == acc.id, BankEntry.amount == ln.amount,
               BankEntry.booking_date.between(tx.date - dt.timedelta(days=tol), tx.date + dt.timedelta(days=tol)))
        .options(selectinload(BankEntry.line).selectinload(JournalLine.transaction))
        .order_by(func.abs(BankEntry.booking_date - tx.date))
        .limit(5)
    ).all()
    out = []
    for e in rows:
        other = e.line.transaction if e.line else None
        if other is not None and (other.id == tx.id or not _standalone(other)):
            continue
        out.append({"entry_id": e.id, "date": e.booking_date, "description": e.description,
                    "booked_as": _tx_brief(other, acc.id) if other else None})
    return out


@router.get("/reconcile/{account_id}")
def reconcile(account_id: int, start: dt.date | None = None, end: dt.date | None = None, month: str | None = None,
              c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Statement vs books for one account and period (a month by default)."""
    acc = _account(db, c, account_id)
    if month:
        start, end = _month_bounds(month)
    if not start or not end:
        raise HTTPException(422, "Give a month (YYYY-MM) or start and end")
    sign = _sign(acc)
    tol = int(get_setting(c.ledger, "match_tolerance_days", 7))
    batches = _batches(db, acc)
    has_balance = any(b.closing_balance is not None for b in batches)

    lines = db.scalars(
        select(BankEntry)
        .where(BankEntry.account_id == acc.id, BankEntry.booking_date.between(start, end))
        .options(selectinload(BankEntry.line).selectinload(JournalLine.transaction).selectinload(Transaction.lines)
                 .selectinload(JournalLine.account))
        .order_by(BankEntry.booking_date, BankEntry.id)
    ).all()
    statement = []
    for e in lines:
        item = {"entry_id": e.id, "date": e.booking_date, "amount": sign * e.amount, "description": e.description,
                "counterparty": e.counterparty, "transaction": None, "line_id": None, "standalone": False,
                "candidates": []}
        if e.line is not None:
            tx = e.line.transaction
            item.update(transaction=_tx_brief(tx, acc.id), line_id=e.line.id, standalone=_standalone(tx))
        else:
            # entries of the books that could be this line
            cands = db.execute(
                select(JournalLine, Transaction).join(Transaction)
                .where(JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None),
                       JournalLine.amount == e.amount,
                       Transaction.date.between(e.booking_date - dt.timedelta(days=tol),
                                                e.booking_date + dt.timedelta(days=tol)))
                .limit(5)
            ).all()
            item["candidates"] = [{"line_id": ln.id, **_tx_brief(t, acc.id)} for ln, t in cands]
        statement.append(item)

    book_rows = db.execute(
        select(JournalLine, Transaction).join(Transaction)
        .where(JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None),
               Transaction.source != "opening", Transaction.date.between(start, end))
        .order_by(Transaction.date, Transaction.id)
    ).all()
    transit = in_transit(db, c.ledger, acc)
    books = [{"line_id": ln.id, "amount": sign * ln.amount, **_tx_brief(tx, acc.id), "in_transit": ln.id in transit,
              "candidates": [] if tx.off_statement else _candidates_for_line(db, acc, ln, tol)}
             for ln, tx in book_rows]

    last = max((b.to_date for b in batches if b.to_date), default=None)
    stop = min(end, last) if last else None
    open_ = reconciliation(db, acc, start - dt.timedelta(days=1))
    close = reconciliation(db, acc, stop) if stop else None
    moving = transit_total(acc, transit, stop) if stop else ZERO
    return {
        "account": {"id": acc.id, "code": acc.code, "name": acc.name, "kind": acc.kind, "type": acc.type,
                    "reconciled_until": acc.reconciled_until},
        "start": start, "end": end, "statement_until": stop, "has_balance": has_balance,
        "covered_until": _month_covered(batches, has_balance, _gaps(batches), start, stop) if stop and stop >= start else None,
        "opening": {"statement": open_["statement_balance"] if has_balance else None, "books": open_["ledger_balance"]},
        "closing": {"statement": close["statement_balance"] if close and has_balance else None,
                    "books": close["ledger_balance"] if close else None,
                    "in_transit": moving,
                    # books minus the entries in transit vs the statement
                    "difference": (close["ledger_balance"] - moving - close["statement_balance"]) if close and has_balance else None},
        "statement": statement,
        "books": books,
        "todo": sum(1 for s in statement if s["transaction"] is None)
                + sum(1 for b in books if not b["off_statement"] and not b["in_transit"]),
    }


class Unmatch(BaseModel):
    entry_id: int


@router.post("/reconcile/unmatch")
def unmatch(body: Unmatch, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Detach a statement line from the entry it was matched to; it gets its own entry (to classify)."""
    from ..worker import worker

    be = db.get(BankEntry, body.entry_id)
    if be is None or be.ledger_id != c.ledger.id:
        raise HTTPException(404, "Statement line not matched")
    new_tx = statement.unlink(db, c.ledger, be)
    db.commit()
    worker.wake()
    return {"transaction_id": new_tx.id}


# ----------------------------------------------------------------------------- register
@router.get("/accounts/{account_id}/register")
def register(account_id: int, start: dt.date, end: dt.date, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Every movement of the account with the running balance, and per day the statement's balance:
    the first day they disagree is where to look.

    Movements are placed on the statement's date when a statement line backs them (an entry may carry
    the value date), otherwise on the entry's date — so both balances are counted the same way."""
    acc = _account(db, c, account_id)
    sign = _sign(acc)
    eff = func.coalesce(BankEntry.booking_date, Transaction.date)
    rows = db.execute(
        select(JournalLine, Transaction, BankEntry.booking_date)
        .join(Transaction)
        .outerjoin(BankEntry, BankEntry.id == JournalLine.bank_entry_id)
        .options(selectinload(Transaction.lines).selectinload(JournalLine.account))
        .where(JournalLine.account_id == acc.id, eff.between(start, end))
        .order_by(eff, Transaction.id, JournalLine.id)
    ).all()
    # opening balance counted the same way: everything placed before ``start``
    before = db.scalar(
        select(func.coalesce(func.sum(JournalLine.amount), 0)).join(Transaction)
        .outerjoin(BankEntry, BankEntry.id == JournalLine.bank_entry_id)
        .where(JournalLine.account_id == acc.id, eff < start)
    )
    opening = sign * Decimal(before)
    batches = _batches(db, acc)
    has_balance = any(b.closing_balance is not None for b in batches)
    last = max((b.to_date for b in batches if b.to_date), default=None)
    transit = in_transit(db, c.ledger, acc)

    bal = opening
    out = []
    for ln, tx, be_date in rows:
        bal += sign * ln.amount
        out.append({"line_id": ln.id, "transaction_id": tx.id, "date": be_date or tx.date, "entry_date": tx.date,
                    "description": tx.description, "counterparty": tx.counterparty, "source": tx.source,
                    "state": tx.state, "accounts": [f"{x.account.code} {x.account.name}" for x in tx.lines if x.account_id != acc.id],
                    "amount": sign * ln.amount, "balance": bal, "on_statement": ln.bank_entry_id is not None,
                    "off_statement": tx.off_statement, "in_transit": ln.id in transit})

    days = []
    if has_balance:
        stmt = defaultdict(lambda: ZERO)
        for d, amt in db.execute(select(BankEntry.booking_date, BankEntry.amount).where(
                BankEntry.account_id == acc.id, BankEntry.booking_date.between(start, end))):
            stmt[d] += amt
        books = defaultdict(lambda: ZERO)
        for r in out:
            books[r["date"]] += r["amount"]
        s_bal = reconciliation(db, acc, start - dt.timedelta(days=1))["statement_balance"]
        b_bal = opening
        opening_day = acc.opening_date if acc.opening_balance is not None else None
        d = start
        while d <= min(end, last or end):
            s_bal += sign * stmt[d]
            if d == opening_day:
                s_bal += acc.opening_balance  # reconciliation() counts it from its date on
            b_bal += books[d]
            if stmt[d] or books[d]:
                # entries in transit are not a difference: the bank has not shown them yet
                moving = transit_total(acc, transit, d)
                days.append({"date": d, "statement": s_bal, "books": b_bal, "in_transit": moving,
                             "difference": b_bal - moving - s_bal})
            d += dt.timedelta(days=1)
    # where a difference appears (or changes): a difference carried from before the period is reported apart
    eve = start - dt.timedelta(days=1)
    opening_diff = (opening - transit_total(acc, transit, eve) - reconciliation(db, acc, eve)["statement_balance"]
                    if has_balance else ZERO)
    prev, first_diff = opening_diff, None
    for x in days:
        if x["difference"] != prev:
            first_diff = x["date"]
            break
    return {"account_id": acc.id, "start": start, "end": end, "opening": opening, "opening_difference": opening_diff,
            "rows": out, "days": days, "first_difference": first_diff, "has_balance": has_balance}


# ----------------------------------------------------------------------------- closing periods
class ReconciledIn(BaseModel):
    date: dt.date | None


@router.put("/accounts/{account_id}/reconciled-until")
def set_reconciled(account_id: int, body: ReconciledIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Close the account up to ``date`` (everything agrees with the statements), or reopen (earlier date / null)."""
    acc = _account(db, c, account_id)
    if body.date and (acc.reconciled_until is None or body.date > acc.reconciled_until):
        problems = closing_problems(db, acc, body.date)
        if problems:
            raise HTTPException(409, " · ".join(problems))
    acc.reconciled_until = body.date
    db.commit()
    return {"reconciled_until": acc.reconciled_until}


def closing_problems(db: Session, acc: Account, date: dt.date) -> list[str]:
    batches = _batches(db, acc)
    last = max((b.to_date for b in batches if b.to_date), default=None)
    out = []
    if last is None or last < date:
        out.append(f"Relevés importés seulement jusqu'au {last:%d.%m.%Y}" if last else "Aucun relevé importé")
        return out
    first = min(b.from_date for b in batches if b.from_date)
    if any(g["before"] <= date for g in _gaps(batches)):
        out.append("Relevé manquant avant cette date")
    rec = reconciliation(db, acc, date)
    if any(b.closing_balance is not None for b in batches) and rec["ledger_balance"] != rec["statement_balance"]:
        out.append(f"Écart de {rec['ledger_balance'] - rec['statement_balance']} entre comptabilité et relevé")
    unbooked = db.scalar(select(func.count(BankEntry.id)).outerjoin(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
                         .where(BankEntry.account_id == acc.id, BankEntry.booking_date <= date, JournalLine.id.is_(None)))
    if unbooked:
        out.append(f"{unbooked} ligne(s) de relevé non comptabilisée(s)")
    start = max(d for d in (first, acc.opening_date) if d)
    unbacked = db.scalar(select(func.count(JournalLine.id)).join(Transaction).where(
        JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None), Transaction.source != "opening",
        Transaction.off_statement.is_(False), Transaction.date.between(start, date)))
    if unbacked:
        out.append(f"{unbacked} écriture(s) absente(s) du relevé")
    return out


# ----------------------------------------------------------------------------- history
def _event_out(db: Session, e: TransactionEvent, check_undo: bool = True) -> dict:
    return {"id": e.id, "transaction_id": e.transaction_id, "at": e.at, "actor": e.actor, "action": e.action,
            "summary": e.summary, "undone_by": e.undone_by,
            "description": (e.after or e.before or {}).get("description"),
            "date": (e.after or e.before or {}).get("date"),
            "can_undo": check_undo and e.undone_by is None and can_undo(db, e)}


@router.get("/transactions/{tx_id}/history")
def tx_history(tx_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    evs = db.scalars(select(TransactionEvent).where(TransactionEvent.ledger_id == c.ledger.id,
                                                    TransactionEvent.transaction_id == tx_id)
                     .order_by(TransactionEvent.id.desc())).all()
    latest = evs[0].id if evs else None
    return [_event_out(db, e, check_undo=e.id == latest or e.action == "deleted") for e in evs]


@router.get("/history")
def history(actor: list[str] = Query(default=[]), limit: int = Query(100, le=500), offset: int = 0,
            c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Recent changes across the ledger (who changed what): the audit trail."""
    q = select(TransactionEvent).where(TransactionEvent.ledger_id == c.ledger.id)
    if actor:
        q = q.where(TransactionEvent.actor.in_(actor))
    evs = db.scalars(q.order_by(TransactionEvent.id.desc()).offset(offset).limit(limit)).all()
    # undo is offered on the latest change of each entry
    seen: set[int] = set()
    out = []
    for e in evs:
        latest = e.transaction_id not in seen
        seen.add(e.transaction_id)
        out.append(_event_out(db, e, check_undo=latest))
    return out


@router.post("/history/{event_id}/undo")
def undo_event(event_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    e = db.get(TransactionEvent, event_id)
    if e is None or e.ledger_id != c.ledger.id:
        raise HTTPException(404, "Change not found")
    tx = undo(db, e)
    db.flush()
    e.undone_by = -1  # replaced by the id of the undo event once written
    db.commit()
    last = db.scalar(select(TransactionEvent.id).where(TransactionEvent.transaction_id == e.transaction_id)
                     .order_by(TransactionEvent.id.desc()).limit(1))
    e.undone_by = last
    db.commit()
    return {"ok": True, "transaction_id": tx.id if tx else None}
