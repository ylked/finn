"""Invoices (bills to pay): booking as a debt, and settlement by payments.

Accounting (accrual): once an invoice is complete it is booked on its issue date

    expense account (category)   +amount
    payable account (2000)       -amount   invoice_id = the invoice

so the expense counts in the month the bill was received and the debt shows in the balance sheet.
A payment is any transaction whose counter side is a payable line carrying the invoice id

    payable account              +paid     invoice_id = the invoice
    bank / card / cash           -paid

The amount still due is minus the sum of the invoice's lines; the invoice is paid when it reaches 0.

An invoice can also be the bill of a debt already in the books (a credit card statement, a loan
instalment): its account is then that liability. What a bill leaves unpaid moves into the next one
("amount of the last bill"): once a newer bill of the same debt exists, an unpaid older one is
``carried`` (closed, nothing to pay; the newer bill is the one to pay). Nothing new is booked, since the purchases are already
counted; a payment is the usual transfer to that account, its line on the account tagged with the invoice

    credit card account          +paid     invoice_id = the invoice
    bank                         -paid

and the amount still due is the invoice amount minus those lines.
Payments are recognised automatically on import (QR reference, creditor IBAN, or amount + name) and
can be linked by hand.

An invoice sent (``direction = out``) asks a person for what is already on their account: the
advances made for them (their share of a purchase, a cost paid for them). It books nothing: those
entries already moved the money from my bank to what they owe me (an asset, not an income). The lines
it bills carry its id; a payment is money in whose counter side is their account, tagged with it

    person's account             +58.00    invoice_id = the invoice   (item: their share of a purchase)
    person's account             +67.00    invoice_id = the invoice   (item)
    person's account            -125.00    invoice_id = the invoice   (payment)
    bank                        +125.00

Its amount is the sum of its items; what is left to pay, the sum of all its lines. It gets the next
number of the year and a payment reference (QR reference with a QR-IBAN, creditor reference
otherwise: qrbill.py), by which the payment is recognised on import.

A bill can have a planned payment (an e-banking order, not executed yet): a date and the account it
will leave from. Nothing is booked, since the money is still owed and the order can change. On import,
a line on that account for exactly what is left, within the matching window of that date, is taken as
its payment even when its text names neither the payee nor the reference. When the statements are past
that window and no payment showed up, the plan is late (the order failed or was cancelled).
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..accounting import (
    PAYMENT_KINDS,
    AccountingError,
    LineIn,
    create_transaction,
    get_setting,
    q,
    set_lines,
    suspense_account,
)
from ..matching import similarity, tokens
from ..merchants import Matcher
from ..models import Account, BankEntry, Invoice, JournalLine, Ledger, Transaction

ZERO = Decimal(0)
# payments are looked for from a few days before the invoice date up to this long after it
LOOKBACK_DAYS = 10
LOOKAHEAD_DAYS = 180


def payable_account(db: Session, ledger_id: int) -> Account:
    acc = db.scalar(
        select(Account)
        .where(Account.ledger_id == ledger_id, Account.kind == "payable", Account.is_group.is_(False),
               Account.is_active)
        .order_by(Account.code)
        .limit(1)
    )
    if acc is not None:
        return acc
    # ledgers created before the 'payable' kind existed, with a custom chart: create one
    parent = db.scalar(select(Account).where(Account.ledger_id == ledger_id, Account.code == "20",
                                             Account.is_group))
    code = "2000"
    while db.scalar(select(Account.id).where(Account.ledger_id == ledger_id, Account.code == code)):
        code = str(int(code) + 1)
    acc = Account(ledger_id=ledger_id, parent_id=parent.id if parent else None, code=code,
                  name="Factures à payer", type="liability", kind="payable")
    db.add(acc)
    db.flush()
    return acc


def open_account(db: Session, ledger: Ledger, inv: Invoice) -> Account:
    """The account the invoice is booked on and settled through: bills payable, or the client's account."""
    if inv.direction == "out":
        acc = db.get(Account, inv.party_account_id) if inv.party_account_id else None
        if acc is None or acc.ledger_id != ledger.id or acc.kind != "receivable" or acc.is_group:
            raise AccountingError("Choose the client's account (a person / client receivable account)")
        return acc
    return payable_account(db, ledger.id)


def party_name(inv: Invoice) -> str | None:
    """Who the invoice is from (in) or for (out)."""
    if inv.direction == "out":
        return inv.party_account.name if inv.party_account else None
    return inv.issuer


def items(db: Session, inv: Invoice) -> list[JournalLine]:
    """The lines an invoice sent bills (what the person owes)."""
    return list(db.scalars(
        select(JournalLine).options(selectinload(JournalLine.transaction))
        .join(Transaction).where(JournalLine.invoice_id == inv.id, JournalLine.amount > 0)
        .order_by(Transaction.date, Transaction.id, JournalLine.id)))


def _paying(inv: Invoice):
    """Condition on the invoice's payment lines (the other side of its booking)."""
    return JournalLine.amount < 0 if inv.direction == "out" else JournalLine.amount > 0


def norm_ref(ref: str | None) -> str:
    """Payment reference without spaces and leading zeros (QR / BVR references are zero-padded)."""
    return re.sub(r"[^0-9A-Z]", "", (ref or "").upper()).lstrip("0")


def norm_iban(iban: str | None) -> str:
    return re.sub(r"[^0-9A-Z]", "", (iban or "").upper())


# ---------------------------------------------------------------------------- state


def settled_account(db: Session, inv: Invoice) -> Account | None:
    """The debt account this invoice is the bill of (credit card...), when it is not a new expense."""
    if inv.account_id is None or inv.direction == "out":
        return None
    acc = db.get(Account, inv.account_id)
    return acc if acc is not None and acc.type == "liability" and acc.kind != "payable" else None


def is_booked(db: Session, inv: Invoice) -> bool:
    """In the books, so payable: its expense booking exists, or it is the complete bill of an existing debt."""
    if inv.transaction_id is not None:
        return True
    if inv.direction == "out":  # what it bills is already in the books
        return db.scalar(select(JournalLine.id).where(JournalLine.invoice_id == inv.id, JournalLine.amount > 0)
                         .limit(1)) is not None
    if settled_account(db, inv) is None:
        return False
    return not missing(inv, db.get(Ledger, inv.ledger_id).base_currency)


def remaining(db: Session, inv: Invoice) -> Decimal:
    """Amount still due."""
    return remaining_many(db, [inv]).get(inv.id, q(inv.amount or 0))


def remaining_many(db: Session, invs: list[Invoice]) -> dict[int, Decimal]:
    """Amount still due of booked invoices (the others: their amount, as entered)."""
    rows = dict(db.execute(
        select(JournalLine.invoice_id, func.sum(JournalLine.amount))
        .where(JournalLine.invoice_id.in_([i.id for i in invs] or [0]))
        .group_by(JournalLine.invoice_id)
    ).all())
    out = {}
    for inv in invs:
        total = Decimal(rows.get(inv.id) or 0)
        if inv.direction == "out":
            out[inv.id] = total  # items (+) and payments (-)
        elif inv.transaction_id is not None:
            out[inv.id] = -total
        elif is_booked(db, inv):
            out[inv.id] = q(inv.amount) - total  # bill of a debt: what the tagged payments have not covered
    return out


def payment_lines(db: Session, inv: Invoice) -> list[JournalLine]:
    return list(db.scalars(
        select(JournalLine)
        .options(selectinload(JournalLine.transaction))
        .where(JournalLine.invoice_id == inv.id, _paying(inv))
        .order_by(JournalLine.id)
    ))


def carried(db: Session, inv: Invoice) -> bool:
    """The bill of a debt (a card) followed by a newer bill of it: what was left unpaid moved into that
    one ("amount of the last bill"), which is the one to pay now."""
    if inv.direction != "in" or inv.issue_date is None or settled_account(db, inv) is None:
        return False
    return db.scalar(select(func.count(Invoice.id)).where(
        Invoice.ledger_id == inv.ledger_id, Invoice.direction == "in", Invoice.account_id == inv.account_id,
        Invoice.status != "draft", Invoice.issue_date > inv.issue_date)) > 0


def status_of(db: Session, inv: Invoice, rem: Decimal) -> str:
    """draft (incomplete), paid, carried (into a newer bill of the same debt) or open."""
    if not is_booked(db, inv):
        return "draft"
    if rem <= 0:
        return "paid"
    return "carried" if carried(db, inv) else "open"


def refresh(db: Session, inv: Invoice, rem: Decimal | None = None) -> str:
    """Recompute the status from the books (the booking may have been deleted, a payment edited...)."""
    db.flush()
    if inv.direction == "out":  # its amount follows the entries it bills (one may have been edited)
        inv.amount = sum((ln.amount for ln in items(db, inv)), ZERO) or inv.amount
    if not is_booked(db, inv):
        inv.status, inv.paid_date = "draft", None
        return inv.status
    rem = remaining(db, inv) if rem is None else rem
    if status_of(db, inv, rem) == "carried":
        inv.status, inv.paid_date = "carried", None
        inv.planned_date, inv.planned_account_id = None, None  # the newer bill is the one to pay
        return inv.status
    if rem <= 0:
        inv.status = "paid"
        inv.planned_date, inv.planned_account_id = None, None  # the order went through
        inv.paid_date = db.scalar(
            select(func.max(Transaction.date)).join(JournalLine)
            .where(JournalLine.invoice_id == inv.id, _paying(inv))
        ) or inv.paid_date or dt.date.today()
    else:
        inv.status, inv.paid_date = "open", None
    return inv.status


def missing(inv: Invoice, base_currency: str) -> list[str]:
    """What prevents booking the invoice."""
    out = []
    if not inv.amount or inv.amount <= 0:
        out.append("amount")
    if (inv.currency or base_currency).upper() != base_currency.upper():
        out.append("currency")
    if inv.direction == "out" and inv.party_account_id is None:
        out.append("client")
    return out


# ---------------------------------------------------------------------------- booking


def book(db: Session, ledger: Ledger, inv: Invoice, *, state: str = "confirmed",
         user_id: int | None = None, matcher: Matcher | None = None, domain: str | None = None) -> Transaction | None:
    """Create or update the booking transaction (expense / payable). Returns None while incomplete,
    and for the bill of an existing debt (nothing to book)."""
    if inv.direction == "out":  # it bills entries already in the books
        refresh(db, inv)
        return None
    if settled_account(db, inv) is not None:
        _drop_booking(db, inv)
        refresh(db, inv)
        # a newer bill of the debt carries what the older ones left unpaid
        for older in db.scalars(select(Invoice).where(
                Invoice.ledger_id == inv.ledger_id, Invoice.direction == "in", Invoice.account_id == inv.account_id,
                Invoice.status == "open", Invoice.id != inv.id)):
            refresh(db, older)
        return None
    if missing(inv, ledger.base_currency):
        return None
    payable = payable_account(db, ledger.id)
    target = inv.account_id
    if target is not None:
        acc = db.get(Account, target)
        if acc is None or acc.ledger_id != ledger.id or acc.is_group or not acc.is_active or acc.id == payable.id:
            target = None
    if target is None:
        target = suspense_account(db, ledger.id).id
    date = inv.issue_date or dt.date.today()
    name = inv.issuer
    label = " ".join(x for x in ("Facture", name or "", inv.number and f"n° {inv.number}") if x)
    tx = inv.transaction
    expense = [LineIn(target, q(inv.amount), inv.description[:500] if inv.description else None)]
    if tx is not None:
        # keep a split over several categories (or an entry the user booked himself) as long as it adds up
        others = [ln for ln in tx.lines if ln.account_id != payable.id]
        if others and sum(ln.amount for ln in others) == q(inv.amount) and (
                len(others) > 1 or others[0].account_id == target or inv.account_id is None):
            expense = [LineIn(ln.account_id, ln.amount, ln.memo, ln.orig_amount, ln.orig_currency, ln.bank_entry_id)
                       for ln in others]
        elif any(ln.bank_entry_id for ln in others):
            # the entry holds a statement line: rebuilding it would leave that line unbooked
            raise AccountingError("The invoice's entry comes from a statement: change its amount or category in the entry")
    lines = [*expense, LineIn(payable.id, -q(inv.amount), None, invoice_id=inv.id)]
    if tx is None:
        tx = create_transaction(db, ledger.id, date, label, lines, source="invoice", state=state,
                                counterparty=name, user_id=user_id)
        inv.transaction_id, inv.transaction = tx.id, tx
    else:
        set_lines(db, tx, lines)
        tx.date = date
        if tx.source == "invoice":  # an entry the user wrote himself keeps its texts
            tx.description, tx.counterparty = label[:500], name
    if any(db.get(Account, ln.account_id).kind == "suspense" for ln in lines):
        tx.state = "unclassified"
    elif tx.state == "unclassified":
        tx.state = state
    # the payee
    if inv.issuer and inv.merchant_id is None:
        m = (matcher or Matcher(db, ledger)).named(inv.issuer.strip(), domain)
        inv.merchant_id = m.id
    if inv.merchant_id and not tx.merchant_locked:
        tx.merchant_id, tx.merchant_locked = inv.merchant_id, True
    refresh(db, inv)
    return tx


def _drop_booking(db: Session, inv: Invoice) -> None:
    """The invoice turned out to be the bill of an existing debt: no expense booking."""
    tx = inv.transaction
    if tx is None:
        return
    inv.transaction_id, inv.transaction = None, None
    if tx.source == "invoice" and not any(ln.bank_entry_id for ln in tx.lines):
        for ln in tx.lines:
            ln.invoice_id = None
        db.flush()
        from . import entries

        entries.delete(db, tx, note="Facture : dette existante, pas de charge / invoice of an existing debt")
    else:  # an entry the user wrote: keep it, just not as this invoice's booking
        for ln in tx.lines:
            if ln.invoice_id == inv.id:
                ln.invoice_id = None
    db.flush()


def adopt(db: Session, ledger: Ledger, inv: Invoice, tx: Transaction) -> None:
    """Make an entry already booked against the payable account (expense / 2000) the invoice's booking.
    Missing invoice fields are taken from the entry."""
    if inv.direction != "in":
        raise AccountingError("Only a bill to pay can take over an existing entry")
    payable = payable_account(db, ledger.id)
    if tx.ledger_id != ledger.id or tx.source == "opening":
        raise AccountingError("Unknown transaction")
    if db.scalar(select(Invoice.id).where(Invoice.transaction_id == tx.id, Invoice.id != inv.id)):
        raise AccountingError("This entry already records another invoice")
    credit = [ln for ln in tx.lines if ln.account_id == payable.id and ln.amount < 0]
    if len(credit) != 1 or (credit[0].invoice_id and credit[0].invoice_id != inv.id):
        raise AccountingError("The entry needs exactly one credit line on the bills payable account")
    ln = credit[0]
    if inv.amount is not None and q(inv.amount) != -ln.amount:
        raise AccountingError(f"The entry is for {-ln.amount}, the invoice for {inv.amount}")
    inv.amount = -ln.amount
    inv.currency = ledger.base_currency
    inv.issue_date = inv.issue_date or tx.date
    inv.issuer = inv.issuer or tx.counterparty or tx.description[:255]
    inv.merchant_id = inv.merchant_id or tx.merchant_id
    expense = [x for x in tx.lines if x is not ln]
    if inv.account_id is None and len(expense) == 1:
        inv.account_id = expense[0].account_id
    ln.invoice_id = inv.id
    inv.transaction_id, inv.transaction = tx.id, tx
    if inv.merchant_id and not tx.merchant_locked:
        tx.merchant_id, tx.merchant_locked = inv.merchant_id, True
    refresh(db, inv)


# ---------------------------------------------------------------------------- invoices sent


def next_number(db: Session, ledger: Ledger, year: int) -> str:
    """The year's next invoice number (2026-001, 2026-002...). The ledger row is locked meanwhile."""
    db.execute(select(Ledger.id).where(Ledger.id == ledger.id).with_for_update())
    used = db.scalars(select(Invoice.number).where(Invoice.ledger_id == ledger.id, Invoice.direction == "out",
                                                   Invoice.number.like(f"{year}-%"))).all()
    n = max((int(x.split("-", 1)[1]) for x in used if x and x.split("-", 1)[1].isdigit()), default=0) + 1
    return f"{year}-{n:03d}"


def issue(db: Session, ledger: Ledger, *, party_account_id: int, line_ids: list[int], description: str | None = None,
          issue_date: dt.date | None = None, due_date: dt.date | None = None, user_id: int | None = None) -> Invoice:
    """An invoice asking a person for entries already on their account (what they owe me): numbered,
    with the payment reference of its QR-bill. Nothing is booked. The creditor (IBAN, address) comes
    from the invoicing settings."""
    from . import qrbill

    try:
        iban, _ = qrbill.creditor(ledger)
    except qrbill.QrBillError as e:
        raise AccountingError(str(e)) from e
    inv = Invoice(ledger_id=ledger.id, direction="out", party_account_id=party_account_id, currency=ledger.base_currency,
                  description=description, created_by=user_id)
    party = open_account(db, ledger, inv)
    lines = list(db.scalars(select(JournalLine).where(JournalLine.id.in_(set(line_ids) or {0}))))
    if not lines or len(lines) != len(set(line_ids)):
        raise AccountingError("Choose the entries to invoice")
    for ln in lines:
        if ln.ledger_id != ledger.id or ln.account_id != party.id:
            raise AccountingError(f"Only entries on {party.code} {party.name} can be invoiced to them")
        if ln.amount <= 0:
            raise AccountingError("Only what they owe (amounts owed to me) can be invoiced")
        if ln.invoice_id:
            raise AccountingError("An entry is already on another invoice")
    from .openitems import settled_lines

    if settled_lines(db, [ln.id for ln in lines]):
        raise AccountingError("An entry is already settled by a payment (matched): undo the match first")
    issue_date = issue_date or dt.date.today()
    cfg = (ledger.settings or {}).get("invoicing") or {}
    inv.issue_date = issue_date
    inv.due_date = due_date or issue_date + dt.timedelta(days=int(cfg.get("due_days") or 30))
    inv.amount = sum((ln.amount for ln in lines), ZERO)
    inv.number = next_number(db, ledger, issue_date.year)
    _, inv.reference = qrbill.reference_for(iban, inv.number)
    inv.iban = iban
    db.add(inv)
    db.flush()
    from ..history import mark

    for ln in lines:
        mark(db, db.get(Transaction, ln.transaction_id), None, f"Facturée / invoiced: n° {inv.number}")
        ln.match_id, ln.invoice_id = None, inv.id  # (what is left of an undone match goes)
    refresh(db, inv)
    return inv


def release(db: Session, inv: Invoice) -> None:
    """An invoice sent is deleted: the entries it billed are open again (its payments are unlinked first)."""
    for ln in items(db, inv):
        ln.invoice_id = None
    db.flush()


def qr_bill(db: Session, ledger: Ledger, inv: Invoice) -> dict:
    """The payment part of an invoice sent: the QR code and what is printed next to it."""
    from . import contacts, qrbill

    if inv.direction != "out":
        raise AccountingError("Only invoices sent have a payment part")
    contact = contacts.of_account(db, inv.party_account_id)
    debtor = contacts.debtor(contact)
    try:
        _, cred = qrbill.creditor(ledger)
        iban = inv.iban or ""
        ref_type = "QRR" if qrbill.is_qr_iban(iban) else "SCOR"
        rem = remaining(db, inv) if inv.status != "draft" else (q(inv.amount) if inv.amount else None)
        amount = rem if rem and rem > 0 else None
        message = " ".join(x for x in (f"Facture {inv.number}", inv.description or "") if x)[:140]
        data = qrbill.payload(iban, cred, amount, inv.currency, ref_type, inv.reference or "", message, debtor)
    except qrbill.QrBillError as e:
        raise AccountingError(str(e)) from e
    return {
        "svg": qrbill.qr_svg(data),
        "iban": qrbill.fmt_iban(iban),
        "creditor": cred.__dict__,
        "reference": qrbill.fmt_reference(inv.reference or ""),
        "reference_type": ref_type,
        "amount": amount,
        "currency": inv.currency,
        "message": message,
        "debtor": party_name(inv),
        # printed under "payable by" when the address is known (otherwise a blank box)
        "debtor_lines": [party_name(inv) or "", *contacts.address_lines(contact)] if debtor else None,
        "debtor_address": [party_name(inv) or "", *contacts.address_lines(contact)],
    }


# ---------------------------------------------------------------------------- payments


def _payment_side(tx: Transaction) -> JournalLine | None:
    src = next((ln for ln in tx.lines if ln.bank_entry_id is not None), None)
    return src or next((ln for ln in tx.lines if ln.account.kind in PAYMENT_KINDS), None)


def link_payment(db: Session, ledger: Ledger, inv: Invoice, tx: Transaction, *, state: str = "confirmed") -> None:
    """Make ``tx`` (money out of a bank / card / cash account) a payment of ``inv``: its counter side
    becomes the payable account (or the debt account the invoice is the bill of), tagged with the invoice."""
    if not is_booked(db, inv):
        raise AccountingError("The invoice is not booked yet (amount missing?)")
    if tx.id == inv.transaction_id:
        raise AccountingError("This is the invoice itself")
    if tx.ledger_id != ledger.id:
        raise AccountingError("Unknown transaction")
    other = {ln.invoice_id for ln in tx.lines if ln.invoice_id and ln.invoice_id != inv.id}
    if other:
        raise AccountingError("This transaction already pays another invoice")
    debt = settled_account(db, inv)
    if debt is not None:
        _link_to_debt(db, inv, tx, debt, state)
        return
    src = _payment_side(tx)
    if inv.direction == "out":
        if src is None or src.amount <= 0:
            raise AccountingError("Only money received (on a bank, card or cash account) can settle an invoice sent")
    elif src is None or src.amount >= 0:
        raise AccountingError("Only a payment (money out of a bank, card or cash account) can settle an invoice")
    others = [ln for ln in tx.lines if ln is not src]
    if any(ln.bank_entry_id for ln in others):
        raise AccountingError("Transfers between two statement lines cannot settle an invoice")
    payable = open_account(db, ledger, inv)
    lines = [LineIn(src.account_id, src.amount, src.memo, src.orig_amount, src.orig_currency, src.bank_entry_id),
             LineIn(payable.id, -src.amount, None, invoice_id=inv.id)]
    set_lines(db, tx, lines)
    tx.state = state
    if tx.ai_status == "pending":
        tx.ai_status = "done"
    tx.ai_reason = f"Paiement / payment: {party_name(inv) or ''} {inv.number or ''}".strip()
    if inv.merchant_id and not tx.merchant_locked:
        tx.merchant_id, tx.merchant_locked = inv.merchant_id, True
    db.flush()
    db.refresh(tx, ["lines"])
    refresh(db, inv)


def _link_to_debt(db: Session, inv: Invoice, tx: Transaction, debt: Account, state: str) -> None:
    """Payment of the bill of a debt: the transfer's line on the debt account carries the invoice."""
    line = next((ln for ln in tx.lines if ln.account_id == debt.id and ln.amount > 0 and not ln.invoice_id), None)
    if line is not None:
        line.invoice_id = inv.id  # already a transfer to the card: just say which bill it pays
    else:
        src = next((ln for ln in tx.lines if ln.amount < 0 and ln.account.kind in PAYMENT_KINDS
                    and ln.account_id != debt.id), None)
        others = [ln for ln in tx.lines if ln is not src]
        if src is None or len(others) != 1 or others[0].bank_entry_id:
            raise AccountingError(f"Choose a payment to {debt.code} {debt.name} or one still to classify")
        set_lines(db, tx, [LineIn(src.account_id, src.amount, src.memo, src.orig_amount, src.orig_currency,
                                  src.bank_entry_id),
                           LineIn(debt.id, -src.amount, None, invoice_id=inv.id)])
        tx.state = state
    if tx.ai_status == "pending":
        tx.ai_status = "done"
    db.flush()
    db.refresh(tx, ["lines"])
    refresh(db, inv)


def unlink_payment(db: Session, ledger: Ledger, inv: Invoice, tx: Transaction) -> None:
    """Not a payment of this invoice after all: the counter side goes back to 'to classify'."""
    mine = [ln for ln in tx.lines if ln.invoice_id == inv.id]
    if not mine or tx.id == inv.transaction_id:
        raise AccountingError("This transaction is not a payment of the invoice")
    if settled_account(db, inv) is not None:
        for ln in mine:  # still a transfer to the card, just not for this bill
            ln.invoice_id = None
        db.flush()
        refresh(db, inv)
        return
    susp = suspense_account(db, ledger.id)
    lines = []
    for ln in tx.lines:
        if ln.invoice_id == inv.id:
            lines.append(LineIn(susp.id, ln.amount, ln.memo))
        else:
            lines.append(LineIn(ln.account_id, ln.amount, ln.memo, ln.orig_amount, ln.orig_currency,
                                ln.bank_entry_id, ln.invoice_id))
    for ln in tx.lines:  # set_lines would carry the link over otherwise
        if ln.invoice_id == inv.id:
            ln.invoice_id = None
    set_lines(db, tx, lines)
    tx.state, tx.ai_reason = "unclassified", None
    tx.merchant_locked = False
    db.flush()
    refresh(db, inv)


def pay_from(db: Session, ledger: Ledger, inv: Invoice, account_id: int, date: dt.date,
             user_id: int | None = None) -> Transaction:
    """Record the payment by hand (e-banking order, cash...). When the bank statement is imported
    later, its line reconciles with this transaction instead of creating a new one."""
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != ledger.id or acc.kind not in PAYMENT_KINDS or acc.is_group:
        raise AccountingError("Choose a bank, card or cash account")
    rem = remaining(db, inv)
    if not is_booked(db, inv) or rem <= 0:
        raise AccountingError("Nothing left to pay")
    payable = settled_account(db, inv) or open_account(db, ledger, inv)
    if acc.id == payable.id:
        raise AccountingError("Choose the account the bill was paid from")
    s = -1 if inv.direction == "out" else 1  # money in for an invoice sent
    word = "Paiement reçu facture" if inv.direction == "out" else "Paiement facture"
    label = " ".join(x for x in (word, inv.number and f"n° {inv.number}", party_name(inv) or "") if x)
    tx = create_transaction(db, ledger.id, date, label,
                            [LineIn(payable.id, s * rem, None, invoice_id=inv.id), LineIn(acc.id, -s * rem)],
                            counterparty=party_name(inv), user_id=user_id)
    if inv.merchant_id:
        tx.merchant_id, tx.merchant_locked = inv.merchant_id, True
    refresh(db, inv)
    return tx


def plan(db: Session, ledger: Ledger, inv: Invoice, account_id: int, date: dt.date) -> Transaction | None:
    """Note the payment ordered in e-banking. Books nothing; returns the payment if it is already imported."""
    if inv.direction != "in":
        raise AccountingError("Only a bill to pay has a planned payment")
    if not is_booked(db, inv) or remaining(db, inv) <= 0:
        raise AccountingError("Nothing left to pay")
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != ledger.id or acc.kind not in PAYMENT_KINDS or acc.is_group:
        raise AccountingError("Choose a bank, card or cash account")
    if acc.id == inv.account_id and settled_account(db, inv) is not None:
        raise AccountingError("Choose the account the bill will be paid from")
    inv.planned_date, inv.planned_account_id = date, acc.id
    db.flush()
    return after_booking(db, ledger, inv)


def overdue(inv: Invoice, today: dt.date | None = None) -> bool:
    """Past its due date with nothing done about it (a planned payment is taken care of)."""
    return (inv.status == "open" and inv.due_date is not None and inv.due_date < (today or dt.date.today())
            and inv.planned_date is None)


def unplan(inv: Invoice) -> None:
    inv.planned_date, inv.planned_account_id = None, None


def _tolerance(ledger: Ledger) -> int:
    return int(get_setting(ledger, "match_tolerance_days", 7))


def _as_planned(inv: Invoice, account_id: int | None, date: dt.date, tol: int) -> bool:
    """A payment from the planned account, around the planned date."""
    return (inv.planned_date is not None and account_id is not None
            and inv.planned_account_id in (None, account_id)
            and abs((date - inv.planned_date).days) <= tol)


def plan_late(db: Session, ledger: Ledger, inv: Invoice) -> bool:
    """Planned, still owed, and the account's statements are past the window without its payment."""
    if inv.status != "open" or inv.planned_date is None or inv.planned_account is None:
        return False
    from ..checks import last_statement_date

    last = last_statement_date(db, inv.planned_account)
    return last is not None and last > inv.planned_date + dt.timedelta(days=_tolerance(ledger))


# ---------------------------------------------------------------------------- matching


def _entry_text(be: BankEntry | None, tx: Transaction) -> str:
    parts = [tx.description, tx.counterparty or ""]
    if be is not None:
        parts += [be.description, be.counterparty or "", be.remittance_info or "", be.end_to_end_id or ""]
    return " ".join(parts)


def _score(inv: Invoice, rem: Decimal, amount_out: Decimal, date: dt.date, text: str,
           cp_iban: str | None, planned: bool = False) -> tuple[bool, float] | None:
    """(strong, score) when the payment can be for this invoice, else None."""
    if inv.issue_date and not (inv.issue_date - dt.timedelta(days=LOOKBACK_DAYS) <= date
                               <= inv.issue_date + dt.timedelta(days=LOOKAHEAD_DAYS)):
        return None
    ref = norm_ref(inv.reference)
    ref_hit = len(ref) >= 6 and ref in re.sub(r"[^0-9A-Z]", "", text.upper())
    # the payee's IBAN identifies a bill to pay; on an invoice sent it is my own
    iban_hit = inv.direction == "in" and bool(inv.iban and cp_iban and norm_iban(inv.iban) == norm_iban(cp_iban))
    if amount_out != rem:
        # a reference names the invoice even for a partial payment
        return (True, 3.0) if ref_hit and 0 < amount_out <= rem else None
    sim = similarity(tokens(party_name(inv)), tokens(text))
    # the exact amount from the account it was ordered from, when it was due to leave
    strong = ref_hit or iban_hit or planned
    return strong, (2 if ref_hit else 0) + (1 if iban_hit else 0) + (1.5 if planned else 0) + sim


def match_entry(db: Session, ledger: Ledger, tx: Transaction, ln: JournalLine, be: BankEntry | None = None) -> Invoice | None:
    """For a new movement ``ln`` on a payment account, with its statement line if it has one: the open
    invoice it pays (money out) or that a client pays (money in)."""
    if ln.amount == 0:
        return None
    direction = "out" if ln.amount > 0 else "in"
    invs = db.scalars(select(Invoice).where(Invoice.ledger_id == ledger.id, Invoice.status == "open",
                                            Invoice.direction == direction)).all()
    if not invs:
        return None
    rems = remaining_many(db, invs)
    text = _entry_text(be, tx)
    tol = _tolerance(ledger)
    scored = []
    for inv in invs:
        s = _score(inv, rems.get(inv.id, ZERO), abs(ln.amount), tx.date, text, be.counterparty_iban if be else None,
                   _as_planned(inv, ln.account_id, be.booking_date if be else tx.date, tol))
        if s is not None:
            scored.append((s, inv))
    return _pick(scored)


def _pick(scored: list) -> Invoice | None:
    """Strong evidence wins; otherwise an exact amount with a matching name, if only one invoice fits."""
    strong = sorted((x for x in scored if x[0][0]), key=lambda x: -x[0][1])
    if strong:
        return strong[0][1]
    named = [x for x in scored if x[0][1] > 0]
    return named[0][1] if len(named) == 1 else None


def find_payment(db: Session, ledger: Ledger, inv: Invoice) -> Transaction | None:
    """For a newly booked invoice: an already imported payment that is not classified yet."""
    rem = remaining(db, inv)
    if not is_booked(db, inv) or rem <= 0:
        return None
    best = None
    tol = _tolerance(ledger)
    for tx, ln, be in _outflows(db, ledger, inv, states=("unclassified", "auto")):
        if abs(ln.amount) != rem:
            continue
        s = _score(inv, rem, abs(ln.amount), tx.date, _entry_text(be, tx), be.counterparty_iban if be else None,
                   _as_planned(inv, ln.account_id, be.booking_date if be else tx.date, tol))
        if s is not None:
            if best is None or s > best[0]:
                best = (s, tx)
    if best is None:
        return None
    (strong, score), tx = best
    return tx if strong or score > 0 else None


def _outflows(db: Session, ledger: Ledger, inv: Invoice, states: tuple[str, ...] | None = None, limit: int = 300):
    """Money out (a bill to pay) or in (an invoice sent) that could be its payment."""
    start = (inv.issue_date or dt.date.today()) - dt.timedelta(days=LOOKBACK_DAYS)
    end = max(inv.due_date or start, start) + dt.timedelta(days=LOOKAHEAD_DAYS)
    stmt = (
        select(Transaction, JournalLine, BankEntry)
        .join(JournalLine, JournalLine.transaction_id == Transaction.id)
        .join(Account, Account.id == JournalLine.account_id)
        .outerjoin(BankEntry, BankEntry.id == JournalLine.bank_entry_id)
        .where(Transaction.ledger_id == ledger.id, Account.kind.in_(PAYMENT_KINDS),
               JournalLine.amount > 0 if inv.direction == "out" else JournalLine.amount < 0,
               Transaction.date.between(start, end), Transaction.source != "opening",
               Transaction.id != (inv.transaction_id or 0))
        .where(~Transaction.lines.any(JournalLine.invoice_id.is_not(None)))
        # the bill of a card is paid by a transfer to it, not by spending on it
        .where(JournalLine.account_id != (inv.account_id if settled_account(db, inv) else 0))
        .order_by(Transaction.date)
        .limit(limit)
    )
    if states:
        stmt = stmt.where(Transaction.state.in_(states))
    return db.execute(stmt).all()


def candidates(db: Session, ledger: Ledger, inv: Invoice, limit: int = 10) -> list[Transaction]:
    """Payments worth proposing for manual linking, best first."""
    rem = remaining(db, inv)
    ref = inv.issue_date or dt.date.today()
    out = []
    issuer = tokens(party_name(inv))
    tol = _tolerance(ledger)
    for tx, ln, be in _outflows(db, ledger, inv):
        text = _entry_text(be, tx)
        sim = similarity(issuer, tokens(text))
        exact = abs(ln.amount) == rem
        if not exact and sim == 0:
            continue
        s = _score(inv, rem, abs(ln.amount), tx.date, text, be.counterparty_iban if be else None,
                   _as_planned(inv, ln.account_id, be.booking_date if be else tx.date, tol))
        out.append(((0 if s and s[0] else 1), (0 if exact else 1), -sim, abs((tx.date - ref).days), tx.id, tx))
    out.sort(key=lambda x: x[:5])
    seen, res = set(), []
    for *_, tx in out:
        if tx.id not in seen:
            seen.add(tx.id)
            res.append(tx)
    return res[:limit]


def after_booking(db: Session, ledger: Ledger, inv: Invoice) -> Transaction | None:
    """Link an already imported payment, if one is recognisable."""
    tx = find_payment(db, ledger, inv)
    if tx is not None:
        db.refresh(tx, ["lines"])
        link_payment(db, ledger, inv, tx, state="auto")
    return tx


def apply_extraction(db: Session, ledger: Ledger, inv: Invoice, data: dict) -> None:
    """Fill what the user has not entered yet from the AI reading, then book the debt (to review)."""
    for field, key in (("issuer", "issuer"), ("number", "number"), ("iban", "iban"), ("reference", "reference"),
                       ("description", "description")):
        if not getattr(inv, field) and data.get(key):
            setattr(inv, field, data[key])
    for field in ("issue_date", "due_date"):
        if getattr(inv, field) is None and data.get(field):
            setattr(inv, field, dt.date.fromisoformat(data[field]))
    if inv.amount is None and data.get("total"):
        inv.amount = q(data["total"])
        inv.currency = data.get("currency") or ledger.base_currency
    was_booked = is_booked(db, inv)
    if inv.account_id is None and data.get("account_code"):
        inv.account_id = db.scalar(select(Account.id).where(Account.ledger_id == ledger.id,
                                                            Account.code == data["account_code"]))
    gaps = missing(inv, ledger.base_currency)
    inv.error = None
    if gaps:
        inv.error = ("Montant en devise étrangère : indiquez le montant en " + ledger.base_currency
                     if "currency" in gaps else "Montant illisible")
        return
    if not was_booked:
        book(db, ledger, inv, state="auto", domain=data.get("website"))
        after_booking(db, ledger, inv)
