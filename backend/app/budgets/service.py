"""Budgets and their lines: every change goes through here, validated.

Rules:
- a budget covers a period (at most 5 years); its lines stay inside it;
- a line is on an expense or income account of the ledger (a group covers its children), with a
  positive amount (natural sign: spent, or received) per frequency over its own date range;
- within a budget, an account and one of its sub-accounts are never both planned: the actuals of a
  group include its children, so totals would count them twice. Several lines on the same account
  are the point (a monthly amount plus a one-off bill).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..books.errors import NotFound
from ..models import BUDGET_FREQUENCIES, Account, Budget, BudgetLine, Ledger
from .plan import add_years

MAX_DAYS = 5 * 366


class BudgetError(ValueError):
    """A budget or line that breaks one of the rules above."""


def get(db: Session, ledger: Ledger, budget_id: int) -> Budget:
    b = db.get(Budget, budget_id)
    if b is None or b.ledger_id != ledger.id:
        raise NotFound("Budget not found")
    return b


def get_line(db: Session, budget: Budget, line_id: int) -> BudgetLine:
    ln = db.get(BudgetLine, line_id)
    if ln is None or ln.budget_id != budget.id:
        raise NotFound("Budget line not found")
    return ln


def _name(name: str | None) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 80:
        raise BudgetError("Give the budget a name (80 characters at most)")
    return name


def _period(start: dt.date, end: dt.date) -> None:
    if end < start:
        raise BudgetError("The period ends before it starts")
    if (end - start).days > MAX_DAYS:
        raise BudgetError("A budget covers at most 5 years")


def create(db: Session, ledger: Ledger, name: str, start: dt.date, end: dt.date, notes: str | None = None) -> Budget:
    _period(start, end)
    b = Budget(ledger_id=ledger.id, name=_name(name), start_date=start, end_date=end, notes=notes or None)
    db.add(b)
    db.flush()
    return b


def update(db: Session, b: Budget, *, name: str | None = None, start: dt.date | None = None,
           end: dt.date | None = None, notes: str | None = None) -> Budget:
    start, end = start or b.start_date, end or b.end_date
    _period(start, end)
    outside = [ln for ln in b.lines if ln.start_date < start or ln.end_date > end]
    if outside:
        raise BudgetError(f"{len(outside)} line(s) would fall outside the period: change them first")
    if name is not None:
        b.name = _name(name)
    if notes is not None:
        b.notes = notes.strip() or None
    b.start_date, b.end_date = start, end
    db.flush()
    return b


def delete(db: Session, b: Budget) -> None:
    db.delete(b)
    db.flush()


def copy(db: Session, b: Budget, name: str, years: int = 1) -> Budget:
    """The same plan, ``years`` later (a budget for next year from this year's)."""
    new = create(db, db.get(Ledger, b.ledger_id), name, add_years(b.start_date, years), add_years(b.end_date, years),
                 b.notes)
    for ln in b.lines:
        db.add(BudgetLine(budget_id=new.id, account_id=ln.account_id, label=ln.label, amount=ln.amount,
                          frequency=ln.frequency, start_date=add_years(ln.start_date, years),
                          end_date=add_years(ln.end_date, years)))
    db.flush()
    db.refresh(new, ["lines"])
    return new


# ---------------------------------------------------------------------------- lines


def _ancestors(db: Session, acc: Account) -> set[int]:
    out, a = set(), acc
    while a.parent_id is not None:
        out.add(a.parent_id)
        a = db.get(Account, a.parent_id)
    return out


def _check_line(db: Session, b: Budget, account_id: int, amount, frequency: str, start: dt.date, end: dt.date,
                line: BudgetLine | None) -> tuple[Account, Decimal]:
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != b.ledger_id:
        raise BudgetError("Unknown account")
    if acc.type not in ("expense", "income"):
        raise BudgetError("Plan expense or income accounts")
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise BudgetError("Invalid amount") from None
    if value <= 0:
        raise BudgetError("The amount must be positive (what is spent, or received)")
    if frequency not in BUDGET_FREQUENCIES:
        raise BudgetError("Unknown frequency")
    if end < start:
        raise BudgetError("The line ends before it starts")
    if start < b.start_date or end > b.end_date:
        raise BudgetError("The line must stay within the budget's period")
    mine = {acc.id} | _ancestors(db, acc)
    for other in b.lines:
        if other is line or other.account_id == acc.id:
            continue
        theirs = {other.account_id} | _ancestors(db, other.account)
        if other.account_id in mine or acc.id in theirs:
            raise BudgetError(f"{other.account.code} {other.account.name} is already planned: plan either the group "
                              "or its accounts, not both")
    return acc, value


def add_line(db: Session, b: Budget, account_id: int, amount, frequency: str, start: dt.date, end: dt.date,
             label: str | None = None) -> BudgetLine:
    acc, value = _check_line(db, b, account_id, amount, frequency, start, end, None)
    ln = BudgetLine(budget_id=b.id, account_id=acc.id, amount=value, frequency=frequency, start_date=start,
                    end_date=end, label=(label or "").strip()[:120] or None)
    db.add(ln)
    db.flush()
    db.refresh(b, ["lines"])
    return ln


def update_line(db: Session, b: Budget, ln: BudgetLine, **changes) -> BudgetLine:
    values = {"account_id": ln.account_id, "amount": ln.amount, "frequency": ln.frequency,
              "start": ln.start_date, "end": ln.end_date, "label": ln.label}
    values.update({k: v for k, v in changes.items() if v is not None})
    acc, value = _check_line(db, b, values["account_id"], values["amount"], values["frequency"], values["start"],
                             values["end"], ln)
    ln.account_id, ln.amount, ln.frequency = acc.id, value, values["frequency"]
    ln.start_date, ln.end_date = values["start"], values["end"]
    if "label" in changes and changes["label"] is not None:
        ln.label = changes["label"].strip()[:120] or None
    db.flush()
    return ln


def delete_line(db: Session, ln: BudgetLine) -> None:
    db.delete(ln)
    db.flush()


def of_ledger(db: Session, ledger: Ledger) -> list[Budget]:
    return list(db.scalars(select(Budget).where(Budget.ledger_id == ledger.id)
                           .order_by(Budget.start_date.desc(), Budget.id.desc())))
