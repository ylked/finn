"""Documents (receipts, invoices, proofs) and the entries they justify."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..accounting import PAYMENT_KINDS, AccountingError, LineIn, q, set_lines, suspense_account
from ..history import mark
from ..models import Account, Invoice, Ledger, Receipt, Transaction
from . import entries


def attach(db: Session, receipt: Receipt, tx: Transaction, *, apply_splits: bool = True, force: bool = False) -> bool:
    """Attach a document to an entry. When the entry is not confirmed yet (or ``force``: the user asked),
    the receipt's split over categories replaces the entry's counter side. Returns True if lines changed.

    Money in (payslip, refund) keeps its classification: a receipt reader spreads amounts over expense
    categories, which says nothing about income."""
    if receipt.ledger_id != tx.ledger_id:
        raise AccountingError("Unknown transaction")
    receipt.transaction_id, receipt.transaction, receipt.status = tx.id, tx, "matched"
    splits = (receipt.extracted or {}).get("splits") or []
    if not apply_splits or not splits or (tx.state == "confirmed" and not force):
        return False
    pay_lines = [ln for ln in tx.lines if ln.account.kind in PAYMENT_KINDS or ln.bank_entry_id]
    if len(pay_lines) != 1:
        return False
    pay = pay_lines[0]
    spent = -pay.amount
    if spent < 0:
        return False
    if abs(sum(Decimal(s["amount"]) for s in splits)) != abs(spent):
        return False
    codes = {s["account_code"] for s in splits}
    accs = {a.code: a for a in db.scalars(select(Account).where(Account.ledger_id == tx.ledger_id, Account.code.in_(codes)))}
    if any(s["account_code"] not in accs for s in splits):
        return False
    lines = [LineIn(pay.account_id, pay.amount, pay.memo, pay.orig_amount, pay.orig_currency, pay.bank_entry_id)]
    lines += [LineIn(accs[s["account_code"]].id, abs(Decimal(s["amount"])), s.get("label") or None) for s in splits]
    mark(db, tx, "receipt" if not force else None,
         f"Justificatif / receipt: {(receipt.extracted or {}).get('merchant') or receipt.filename}")
    try:
        set_lines(db, tx, lines)
    except AccountingError:
        return False
    if not force:
        tx.state = "auto"
    merchant = (receipt.extracted or {}).get("merchant")
    tx.ai_reason = f"Reçu / receipt: {merchant or receipt.filename}"
    if merchant and not tx.counterparty:
        tx.counterparty = str(merchant)[:255]
    return True


def detach(db: Session, receipt: Receipt) -> None:
    receipt.transaction_id, receipt.transaction = None, None
    receipt.status = "unmatched" if receipt.extracted else "manual"


def create_entry(db: Session, ledger: Ledger, receipt: Receipt, payment_account_id: int,
                 splits: list[dict] | None, user_id: int | None) -> Transaction:
    """Book a receipt as an expected expense; the statement line reconciles with it on import.
    Splits given by the user make a confirmed entry; splits read by the AI one to review."""
    ex = receipt.extracted or {}
    if not ex.get("total"):
        raise AccountingError("Receipt total unknown; edit the receipt first")
    pay = db.get(Account, payment_account_id)
    if pay is None or pay.ledger_id != ledger.id or pay.is_group:
        raise AccountingError("Invalid payment account")
    total = q(ex["total"])
    lines = [LineIn(pay.id, -total)]
    state = "confirmed"
    if splits:
        lines += [LineIn(int(s["account_id"]), q(s["amount"]), s.get("memo")) for s in splits]
    elif ex.get("splits"):
        codes = {s["account_code"]: s for s in ex["splits"]}
        for a in db.scalars(select(Account).where(Account.ledger_id == ledger.id, Account.code.in_(codes))):
            lines.append(LineIn(a.id, q(codes[a.code]["amount"]), codes[a.code].get("label")))
        state = "auto"
    if len(lines) < 2:
        lines.append(LineIn(suspense_account(db, ledger.id).id, total))
    try:
        date = dt.date.fromisoformat(str(ex.get("date"))[:10])
    except ValueError:
        date = dt.date.today()
    tx = entries.create(db, ledger, date=date, description=str(ex.get("merchant") or receipt.filename), lines=lines,
                        source="receipt", state=state, counterparty=ex.get("merchant"), user_id=user_id,
                        detect_merchant=False)
    receipt.transaction_id, receipt.transaction, receipt.status = tx.id, tx, "matched"
    return tx


def delete(db: Session, receipt: Receipt, *, keep_entry: bool = False) -> tuple[int | None, str]:
    """Delete a document. The entry it alone created (no statement line, no other document, no
    invoice) goes with it unless ``keep_entry``: it would have nothing to justify it.
    Returns (id of the deleted entry, path of the file to remove once committed: ``remove_file``)."""
    tx = receipt.transaction
    orphan = (
        not keep_entry and tx is not None and tx.source == "receipt"
        and not any(ln.bank_entry_id or ln.invoice_id for ln in tx.lines)
        and all(o.id == receipt.id for o in tx.receipts)
        and not db.scalar(select(Invoice.id).where(Invoice.transaction_id == tx.id))
    )
    path, name = receipt.storage_path, receipt.filename
    db.delete(receipt)
    db.flush()
    deleted = None
    if orphan:
        db.expire(tx, ["receipts"])
        entries.delete(db, tx, note=f"Justificatif supprimé / document deleted: {name}")
        deleted = tx.id
    return deleted, path


def remove_file(path: str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass
