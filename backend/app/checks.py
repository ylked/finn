"""Book checks: is every account that receives statements complete and in agreement with them?

For each account with imported statements:
- coverage: imported from / up to which date, and how long ago;
- statement continuity: each statement's opening balance equals the previous closing balance
  (otherwise a statement is missing), and no long date gap between statements;
- agreement: books balance vs the last statement's closing balance;
- statement lines not booked yet;
- entries on the account that no statement line backs, within the period the statements cover
  (typed by hand, from a receipt, half of a transfer classified elsewhere): each comes with the
  statement line that probably is the same movement, when there is one;
- entries in transit, waiting for the next import (normal, informational): dated after the last
  statement, or a few days before its end and not yet on it (a card payment reaches the bank a few
  days later). The books balance minus these agrees with the statement, as in any bank
  reconciliation; an entry still missing once later statements cover it becomes a problem.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .accounting import get_setting
from .models import Account, BankEntry, ImportBatch, JournalLine, Ledger, Transaction

STALE_DAYS = 10  # a statement account not imported for longer than this is flagged
GAP_DAYS = 7  # statements further apart than this (without balances to compare) are flagged


def _gaps(batches: list[ImportBatch]) -> list[dict]:
    """Holes between consecutive statements: balances that do not follow, or a long date gap."""
    out = []
    dated = sorted((b for b in batches if b.from_date and b.to_date), key=lambda b: (b.from_date, b.to_date, b.id))
    prev = None
    for b in dated:
        if prev is not None and b.from_date > prev.to_date:
            if b.opening_balance is not None and prev.closing_balance is not None:
                if b.opening_balance != prev.closing_balance:
                    out.append({"after": prev.to_date, "before": b.from_date,
                                "missing_amount": b.opening_balance - prev.closing_balance})
            elif (b.from_date - prev.to_date).days > GAP_DAYS:
                out.append({"after": prev.to_date, "before": b.from_date, "missing_amount": None})
        if prev is None or b.to_date >= prev.to_date:
            prev = b
    return out


def _tx_brief(tx: Transaction, amount: Decimal, sign: int) -> dict:
    return {"transaction_id": tx.id, "line_id": None, "date": tx.date, "description": tx.description,
            "amount": sign * amount, "source": tx.source, "state": tx.state}


def _duplicate(db: Session, acc: Account, ln: JournalLine, tx: Transaction, tol: int):
    """The statement line, already booked as another entry, that is probably the same movement as ``ln``."""
    return db.execute(
        select(BankEntry, JournalLine)
        .join(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
        .where(BankEntry.account_id == acc.id, BankEntry.amount == ln.amount,
               BankEntry.booking_date.between(tx.date - dt.timedelta(days=tol), tx.date + dt.timedelta(days=tol)),
               JournalLine.transaction_id != tx.id)
        .order_by(func.abs(BankEntry.booking_date - tx.date))
        .limit(1)
    ).first()


def _unbacked_lines(acc: Account):
    """Lines on ``acc`` that no statement line backs and that should be on a statement."""
    return (
        select(JournalLine, Transaction)
        .join(Transaction)
        .where(JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None), Transaction.source != "opening",
               Transaction.off_statement.is_(False))
        .order_by(Transaction.date, Transaction.id)
    )


def last_statement_date(db: Session, acc: Account) -> dt.date | None:
    return db.scalar(select(func.max(ImportBatch.to_date)).where(ImportBatch.account_id == acc.id))


def in_transit(db: Session, ledger: Ledger, acc: Account) -> dict[int, tuple[dt.date, Decimal]]:
    """Entries the statements cannot show yet, by line id: (date, amount as booked).

    Dated after the last statement, or within the matching window before its end (the bank books a
    card payment a few days after the purchase) without being a duplicate of a statement line."""
    last = last_statement_date(db, acc)
    if last is None:
        return {}
    tol = int(get_setting(ledger, "match_tolerance_days", 7))
    out = {}
    for ln, tx in db.execute(_unbacked_lines(acc).where(Transaction.date > last - dt.timedelta(days=tol))):
        if tx.date > last or _duplicate(db, acc, ln, tx, tol) is None:
            out[ln.id] = (tx.date, ln.amount)
    return out


def transit_total(acc: Account, transit: dict[int, tuple[dt.date, Decimal]], at: dt.date) -> Decimal:
    """In-transit amount up to ``at``, in the account's natural sign (as ``reconciliation`` balances)."""
    raw = sum((a for d, a in transit.values() if d <= at), Decimal(0))
    return raw if acc.type in ("asset", "expense") else -raw


def _off_statement(db: Session, acc: Account, at: dt.date) -> Decimal:
    """What the entries marked as on no statement moved on the account up to ``at`` (its natural sign)."""
    total = db.scalar(select(func.coalesce(func.sum(JournalLine.amount), 0)).join(Transaction).where(
        JournalLine.account_id == acc.id, JournalLine.bank_entry_id.is_(None), Transaction.off_statement.is_(True),
        Transaction.date <= at))
    return Decimal(total) * (1 if acc.type in ("asset", "expense") else -1)


def account_check(db: Session, ledger: Ledger, acc: Account, today: dt.date) -> dict:
    batches = list(db.scalars(select(ImportBatch).where(ImportBatch.account_id == acc.id)))
    first = min((b.from_date for b in batches if b.from_date), default=None)
    last = max((b.to_date for b in batches if b.to_date), default=None)
    last_import = max((b.created_at for b in batches), default=None)
    closing_batch = max((b for b in batches if b.closing_balance is not None and b.to_date),
                        key=lambda b: (b.to_date, b.id), default=None)
    sign = 1 if acc.type in ("asset", "expense") else -1
    tol = int(get_setting(ledger, "match_tolerance_days", 7))

    transit = in_transit(db, ledger, acc)
    balance = None
    if closing_batch is not None:
        rec = reconciliation(db, acc, closing_batch.to_date)
        moving = transit_total(acc, transit, closing_batch.to_date)
        balance = {
            "date": closing_batch.to_date,
            "statement": closing_batch.closing_balance,
            "books": rec["ledger_balance"],
            "in_transit": moving,
            # books minus what is in transit vs the statement: anything left is a real difference
            "difference": rec["ledger_balance"] - moving - closing_batch.closing_balance,
            # the imported lines, with the entries marked as on no statement (a card's payments known only from
            # its PDF bills...), add up to the closing balance (else lines or the opening balance are missing)
            "lines_complete": rec["statement_balance"] + _off_statement(db, acc, closing_batch.to_date)
                              == closing_batch.closing_balance,
        }

    unbooked = db.scalars(
        select(BankEntry)
        .outerjoin(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
        .where(BankEntry.account_id == acc.id, JournalLine.id.is_(None))
        .order_by(BankEntry.booking_date)
    ).all()

    # lines on this account with no statement line behind them
    start = max(d for d in (first, acc.opening_date) if d) if (first or acc.opening_date) else None
    unbacked, waiting = [], []
    for ln, tx in db.execute(_unbacked_lines(acc)):
        if start and tx.date < start:
            continue
        item = _tx_brief(tx, ln.amount, sign) | {"line_id": ln.id}
        if ln.id in transit:
            waiting.append(item)
            continue
        cand = _duplicate(db, acc, ln, tx, tol)
        if cand:
            be, other = cand
            ot = other.transaction
            standalone = ot.source in ("bank", "csv") and sum(1 for x in ot.lines if x.bank_entry_id) == 1
            item["duplicate_of"] = {
                "entry_id": be.id, "transaction_id": ot.id, "date": be.booking_date, "description": be.description,
                "accounts": [f"{x.account.code} {x.account.name}" for x in ot.lines if x.account_id != acc.id],
                "can_merge": standalone,
            }
        unbacked.append(item)

    days = (today - last).days if last else None
    return {
        "account_id": acc.id, "code": acc.code, "name": acc.name, "kind": acc.kind,
        "first_date": first, "last_date": last, "last_import_at": last_import, "days_since": days,
        "stale": days is not None and days > STALE_DAYS,
        "reconciled_until": acc.reconciled_until,
        "balance": balance,
        "gaps": _gaps(batches),
        "unbooked": [{"entry_id": e.id, "date": e.booking_date, "amount": e.amount, "description": e.description}
                     for e in unbooked[:50]],
        "unbooked_count": len(unbooked),
        "unbacked": unbacked[:100],
        "unbacked_count": len(unbacked),
        "waiting": waiting[:50],
        "waiting_count": len(waiting),
    }


def books_check(db: Session, ledger: Ledger, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    ids = set(db.scalars(select(ImportBatch.account_id).where(ImportBatch.ledger_id == ledger.id).distinct()))
    accounts = db.scalars(select(Account).where(Account.id.in_(ids or {0})).order_by(Account.code)).all()
    rows = [account_check(db, ledger, a, today) for a in accounts]
    errors = sum(
        (1 if r["balance"] and r["balance"]["difference"] != 0 else 0)
        + (1 if r["balance"] and not r["balance"]["lines_complete"] else 0)
        + len(r["gaps"]) + r["unbooked_count"] + r["unbacked_count"]
        for r in rows
    )
    # the rules of the books (app/integrity.py); unbooked lines are already counted per account above
    from . import integrity

    issues = [i for i in integrity.run(db, ledger.id) if i["check"] != "unbooked_statement_line"]
    errors += sum(1 for i in issues if i["severity"] == "error" or i["check"] in integrity.SUSPICIOUS)
    return {"accounts": rows, "errors": errors, "stale": sum(1 for r in rows if r["stale"]), "date": today,
            "integrity": issues}


def reconciliation(db: Session, account: Account, at: dt.date) -> dict:
    """Balances of an account at a date: bank view (opening + statement entries) vs ledger view."""
    opening = Decimal(0)
    if account.opening_balance is not None and account.opening_date and account.opening_date <= at:
        opening = account.opening_balance
    entries_sum = db.scalar(
        select(func.coalesce(func.sum(BankEntry.amount), 0)).where(
            BankEntry.account_id == account.id, BankEntry.booking_date <= at
        )
    )
    # books counted the way the statement counts: a line backed by a statement line on that line's
    # booking date (entries may carry the value date), other lines on their entry's date
    raw_ledger = db.scalar(
        select(func.coalesce(func.sum(JournalLine.amount), 0))
        .join(Transaction)
        .outerjoin(BankEntry, BankEntry.id == JournalLine.bank_entry_id)
        .where(JournalLine.account_id == account.id,
               func.coalesce(BankEntry.booking_date, Transaction.date) <= at)
    )
    ledger_bal = Decimal(raw_ledger) if account.type in ("asset", "expense") else -Decimal(raw_ledger)
    sign = 1 if account.type in ("asset", "expense") else -1
    unbooked = db.scalar(
        select(func.count(BankEntry.id))
        .outerjoin(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
        .where(BankEntry.account_id == account.id, JournalLine.id.is_(None))
    )
    return {
        "date": at,
        "statement_balance": opening + sign * Decimal(entries_sum),
        "ledger_balance": ledger_bal,
        "unbooked_entries": unbooked,
    }
