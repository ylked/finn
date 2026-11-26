"""Entries: create, edit, classify, confirm, delete, absorb.

The single place where entries are created, changed and deleted (statement links: statement.py).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..accounting import AccountingError, LineIn, create_transaction, q, set_lines, suspense_account
from ..history import mark
from ..models import Account, Invoice, JournalLine, Ledger, Transaction
from .errors import Conflict, NotFound


def load(db: Session, ledger_id: int, tx_id: int, *, lock: bool = False) -> Transaction:
    stmt = (
        select(Transaction)
        .options(selectinload(Transaction.lines).selectinload(JournalLine.account), selectinload(Transaction.receipts),
                 selectinload(Transaction.merchant))
        .where(Transaction.id == tx_id, Transaction.ledger_id == ledger_id)
    )
    if lock:
        stmt = stmt.with_for_update(of=Transaction)
    tx = db.scalar(stmt)
    if tx is None:
        raise NotFound("Transaction not found")
    return tx


def _suspense_ids(db: Session, ledger_id: int) -> set[int]:
    return set(db.scalars(select(Account.id).where(Account.ledger_id == ledger_id, Account.kind == "suspense")))


def state_for(db: Session, ledger_id: int, lines: list[LineIn] | list[JournalLine], wanted: str) -> str:
    """An entry with an unclassified (suspense) line is 'unclassified' whatever was asked."""
    return "unclassified" if any(ln.account_id in _suspense_ids(db, ledger_id) for ln in lines) else wanted


def refresh_invoices(db: Session, ids: set[int]) -> None:
    from .invoices import refresh

    for inv in db.scalars(select(Invoice).where(Invoice.id.in_(ids or {0}))):
        refresh(db, inv)


# ----------------------------------------------------------------------------- create / edit
def create(db: Session, ledger: Ledger, *, date: dt.date, description: str, lines: list[LineIn],
           source: str = "manual", state: str = "confirmed", counterparty: str | None = None,
           notes: str | None = None, user_id: int | None = None, detect_merchant: bool = True) -> Transaction:
    """A new entry. Statement links are made by statement.py only."""
    if any(ln.bank_entry_id for ln in lines):
        raise AccountingError("Bank links are created by imports only")
    tx = create_transaction(db, ledger.id, date, description, lines, source=source,
                            state=state_for(db, ledger.id, lines, state), counterparty=counterparty, notes=notes,
                            user_id=user_id)
    if detect_merchant:
        from ..merchants import Matcher

        Matcher(db, ledger).detect(tx)
    return tx


def edit(db: Session, ledger: Ledger, tx: Transaction, *, date: dt.date, description: str,
         counterparty: str | None, notes: str | None, lines: list[LineIn], confirm: bool) -> Transaction:
    """Change an entry. Statement-backed lines keep their account and amount. Transfer halves are
    merged only when the entry's accounts changed (classifying reveals a transfer; a rename does not)."""
    if tx.source == "opening":
        raise Conflict("Edit opening balances from the account settings")
    linked = {ln.bank_entry_id: ln for ln in tx.lines if ln.bank_entry_id}
    incoming = {ln.bank_entry_id: ln for ln in lines if ln.bank_entry_id}
    if set(incoming) != set(linked):
        raise AccountingError("Lines coming from a bank statement cannot be removed or added")
    for be_id, ln in linked.items():
        new = incoming[be_id]
        if new.account_id != ln.account_id or q(new.amount) != ln.amount:
            raise AccountingError("Account and amount of statement lines cannot be changed")
    accounts_before = sorted(ln.account_id for ln in tx.lines)
    invoices = {ln.invoice_id for ln in tx.lines if ln.invoice_id}
    set_lines(db, tx, lines)
    refresh_invoices(db, invoices)
    db.flush()
    db.refresh(tx, ["lines"])
    if sorted(ln.account_id for ln in tx.lines) != accounts_before:
        from .statement import merge_transfer

        merge_transfer(db, tx)
    text_changed = (tx.description, tx.counterparty) != (description, counterparty)
    tx.date, tx.description, tx.counterparty, tx.notes = date, description[:500], counterparty, notes
    if text_changed or tx.merchant_id is None:
        from ..merchants import Matcher

        db.flush()
        db.refresh(tx, ["lines"])
        Matcher(db, ledger).detect(tx)
    tx.state = state_for(db, ledger.id, tx.lines, "confirmed" if confirm else "auto")
    if tx.ai_status == "pending":
        tx.ai_status = "done"
    return tx


def counter_and_suspense(tx: Transaction) -> tuple[JournalLine | None, list[JournalLine]]:
    """(the payment side: statement-backed line or bank/card/cash line, the suspense lines)."""
    from ..accounting import PAYMENT_KINDS

    source = next((ln for ln in tx.lines if ln.bank_entry_id is not None), None)
    if source is None:
        source = next((ln for ln in tx.lines if ln.account.kind in PAYMENT_KINDS), None)
    return source, [ln for ln in tx.lines if ln.account.kind == "suspense"]


def classify(db: Session, tx: Transaction, account: Account, *, state: str, reason: str,
             confidence: float | None, actor: str) -> bool:
    """Put the single unclassified (suspense) line of ``tx`` on ``account`` (rule, AI, person match)."""
    _, suspense = counter_and_suspense(tx)
    if len(suspense) != 1:
        return False
    mark(db, tx, actor, reason[:300])
    suspense[0].account_id = account.id
    suspense[0].account = account
    tx.state = state
    tx.ai_reason = reason[:2000]
    tx.ai_confidence = confidence
    from .statement import merge_transfer

    merge_transfer(db, tx)
    return True


def reclassify(db: Session, ledger: Ledger, tx: Transaction) -> Transaction:
    """Put the counter side back on suspense and queue the AI again."""
    src, _ = counter_and_suspense(tx)
    if src is None:
        raise AccountingError("Only transactions with a payment account can be re-classified")
    if any(ln.invoice_id for ln in tx.lines):
        raise Conflict("This entry books or pays an invoice; unlink it from the invoice first")
    # statement-backed lines stay (the payment side, or both halves of a transfer); the rest goes to suspense
    kept = [ln for ln in tx.lines if ln.bank_entry_id] or [src]
    rest = -sum((ln.amount for ln in kept), Decimal(0))
    if rest == 0:
        raise Conflict("Both sides of this entry come from statements: nothing to classify")
    susp = suspense_account(db, ledger.id)
    set_lines(db, tx, [LineIn(ln.account_id, ln.amount, ln.memo, ln.orig_amount, ln.orig_currency, ln.bank_entry_id)
                       for ln in kept] + [LineIn(susp.id, rest)])
    tx.state, tx.ai_status, tx.ai_attempts, tx.ai_reason = "unclassified", "pending", 0, None
    return tx


def confirm_many(db: Session, ledger_id: int, ids: list[int]) -> int:
    txs = db.scalars(
        select(Transaction).options(selectinload(Transaction.lines).selectinload(JournalLine.account))
        .where(Transaction.ledger_id == ledger_id, Transaction.id.in_(ids))
    ).all()
    n = 0
    for tx in txs:
        if tx.state == "auto" and not any(ln.account.kind == "suspense" for ln in tx.lines):
            tx.state = "confirmed"
            n += 1
    return n


def bulk_account(db: Session, ledger: Ledger, ids: list[int], account_id: int, from_account_id: int | None,
                 confirm: bool) -> dict:
    """Move many entries to another account. Statement-backed lines and invoice lines never move."""
    target = db.get(Account, account_id)
    if target is None or target.ledger_id != ledger.id or target.is_group or not target.is_active:
        raise AccountingError("Invalid target account")
    txs = db.scalars(
        select(Transaction).options(selectinload(Transaction.lines).selectinload(JournalLine.account))
        .where(Transaction.ledger_id == ledger.id, Transaction.id.in_(ids)).with_for_update(of=Transaction)
    ).all()
    updated, skipped, merged = 0, [], set()
    for tx in txs:
        if tx.id in merged:
            continue
        if tx.source == "opening":
            skipped.append({"id": tx.id, "reason": "opening"})
            continue
        if from_account_id is not None:
            lines = [ln for ln in tx.lines if ln.account_id == from_account_id]
            if not lines:
                skipped.append({"id": tx.id, "reason": "account_not_used"})
                continue
            if any(ln.bank_entry_id for ln in lines):
                skipped.append({"id": tx.id, "reason": "statement_line"})
                continue
        else:
            src, _ = counter_and_suspense(tx)
            others = [ln for ln in tx.lines if ln is not src and not ln.bank_entry_id]
            if src is None or len(others) != 1:
                skipped.append({"id": tx.id, "reason": "split" if src is not None else "no_payment_side"})
                continue
            lines = others
        if any(ln.invoice_id for ln in lines):
            skipped.append({"id": tx.id, "reason": "invoice"})
            continue
        if any(ln.account_id == target.id for ln in tx.lines if ln not in lines):
            skipped.append({"id": tx.id, "reason": "same_account"})
            continue
        for ln in lines:
            ln.account_id, ln.account = target.id, target
        if any(ln.account.kind == "suspense" for ln in tx.lines):
            tx.state = "unclassified"
        elif confirm:
            tx.state = "confirmed"
        elif tx.state == "unclassified":
            tx.state = "auto"
        if tx.ai_status == "pending":
            tx.ai_status = "done"
        from .statement import merge_transfer

        merged.update(merge_transfer(db, tx))
        updated += 1
    return {"updated": updated, "skipped": skipped, "merged": len(merged)}


def set_off_statement(db: Session, tx: Transaction, value: bool) -> Transaction:
    tx.off_statement = value
    return tx


# ----------------------------------------------------------------------------- delete / absorb
def delete(db: Session, tx: Transaction, *, note: str | None = None) -> None:
    """The one way to delete an entry. Refused while a statement line backs it (unlink first, or
    delete the import). Its documents become unmatched, an invoice it books turns back into a draft,
    the invoices it pays are recomputed."""
    if tx.source == "opening":
        raise Conflict("Remove opening balances from the account settings")
    if any(ln.bank_entry_id for ln in tx.lines):
        raise Conflict("This transaction is backed by a bank statement; unlink the statement line or delete the import")
    if note:
        mark(db, tx, None, note)
    for r in list(tx.receipts):
        r.transaction_id, r.transaction = None, None
        r.status = "unmatched" if r.extracted else "manual"
    invoices = {ln.invoice_id for ln in tx.lines if ln.invoice_id}
    for inv in db.scalars(select(Invoice).where(Invoice.transaction_id == tx.id)):
        inv.transaction_id, inv.transaction = None, None  # its booking is gone: a draft again
        invoices.add(inv.id)
    db.delete(tx)
    db.flush()
    refresh_invoices(db, invoices)


def absorb(db: Session, src: Transaction, into: Transaction, *, actor: str | None = None,
           why: str = "même mouvement / same movement") -> None:
    """Fold ``src`` (a duplicate of ``into``) into ``into``: documents, merchant and notes move over,
    then ``src`` is deleted. Its statement links must have been moved first."""
    if src.id == into.id:
        raise Conflict("An entry cannot absorb itself")
    if any(x.invoice_id for x in src.lines) or db.scalar(select(Invoice.id).where(Invoice.transaction_id == src.id)):
        raise Conflict("The entry is linked to an invoice; unlink it first")
    for r in list(src.receipts):
        r.transaction, r.status = into, "matched"
    if into.merchant_id is None and src.merchant_id is not None:
        into.merchant_id = src.merchant_id
    if src.notes:
        into.notes = f"{into.notes}\n{src.notes}" if into.notes else src.notes
    mark(db, src, actor, f"Fusionnée dans #{into.id} ({why}) / merged into #{into.id}")
    mark(db, into, None, f"Fusion avec #{src.id} / merged with #{src.id}")
    db.flush()
    db.refresh(src, ["receipts"])
    delete(db, src)


def total(tx: Transaction) -> Decimal:
    return sum((ln.amount for ln in tx.lines if ln.amount > 0), Decimal(0))
