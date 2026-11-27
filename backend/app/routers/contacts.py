"""People (and organisations) I owe money to or who owe me: details, shared page, e-mails."""

from __future__ import annotations

import logging
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import mailer
from ..accounting import AccountingError
from ..auth import Ctx, ctx, writer
from ..books import contacts
from ..db import get_db
from ..models import Contact, Invoice, JournalLine, utcnow

router = APIRouter(prefix="/api/contacts", tags=["contacts"])
log = logging.getLogger("finn.contacts")


def _out(c: Contact, balance: Decimal | None = None) -> dict:
    a = c.account
    return {
        "id": c.id, "kind": c.kind, "name": a.name,
        "account": {"id": a.id, "code": a.code, "name": a.name, "is_active": a.is_active},
        **{k: getattr(c, k) for k in (*contacts.FIELDS, "country", "locale")},
        "share_url": contacts.share_url(c), "shared_at": c.shared_at,
        # + they owe me, - I owe them
        "balance": balance,
    }


def _balances(db: Session, account_ids: list[int]) -> dict[int, Decimal]:
    return dict(db.execute(select(JournalLine.account_id, func.sum(JournalLine.amount))
                           .where(JournalLine.account_id.in_(account_ids or [0]))
                           .group_by(JournalLine.account_id)).all())


def _one(db: Session, c: Contact) -> dict:
    return _out(c, _balances(db, [c.account_id]).get(c.account_id) or Decimal(0))


@router.get("")
def list_contacts(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Every person's account with its contact (created on first look)."""
    cs = contacts.ensure_all(db, c.ledger.id)
    db.commit()
    bal = _balances(db, [x.account_id for x in cs])
    return [_out(x, bal.get(x.account_id) or Decimal(0)) for x in cs]


@router.get("/account/{account_id}")
def by_account(account_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    from ..models import Account

    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != c.ledger.id:
        raise HTTPException(404, "Account not found")
    try:
        x = contacts.ensure(db, acc)
    except AccountingError as e:
        raise HTTPException(422, str(e)) from e
    db.commit()
    return _one(db, x)


@router.get("/{cid}")
def get_contact(cid: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return _one(db, contacts.get(db, c.ledger, cid))


class ContactIn(BaseModel):
    name: str | None = Field(None, max_length=70)
    kind: str | None = Field(None, pattern="^(person|organisation)$")
    street: str | None = None
    building: str | None = None
    postcode: str | None = None
    town: str | None = None
    country: str | None = None
    email: str | None = None
    phone: str | None = None
    iban: str | None = None
    locale: str | None = None
    notes: str | None = None


@router.post("")
def create(body: ContactIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """A new person (or organisation) and their running account."""
    if not (body.name or "").strip():
        raise HTTPException(422, "Name required")
    data = body.model_dump(exclude_unset=True)
    name = data.pop("name")
    try:
        x = contacts.create(db, c.ledger, name, data)
    except AccountingError as e:
        raise HTTPException(422, str(e)) from e
    from ..ai.classify import apply_rules_to_unclassified

    apply_rules_to_unclassified(db, c.ledger.id)
    db.commit()
    return _one(db, x)


@router.patch("/{cid}")
def update(cid: int, body: ContactIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    x = contacts.get(db, c.ledger, cid)
    try:
        contacts.update(db, x, body.model_dump(exclude_unset=True))
    except AccountingError as e:
        raise HTTPException(422, str(e)) from e
    db.commit()
    return _one(db, x)


@router.post("/{cid}/share")
def share(cid: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """A link to their page (balance, invoices, how to pay, history). A new one replaces the old."""
    x = contacts.get(db, c.ledger, cid)
    contacts.share(db, x)
    db.commit()
    return _one(db, x)


@router.delete("/{cid}/share")
def unshare(cid: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    x = contacts.get(db, c.ledger, cid)
    contacts.unshare(db, x)
    db.commit()
    return _one(db, x)


def _invoice(db: Session, c: Ctx, iid: int | None) -> Invoice | None:
    if iid is None:
        return None
    inv = db.get(Invoice, iid)
    if inv is None or inv.ledger_id != c.ledger.id:
        raise HTTPException(404, "Invoice not found")
    return inv


@router.get("/{cid}/email")
def email_draft(cid: int, invoice_id: int | None = None, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """The e-mail to send (invoice, or the balance between us), to edit before sending."""
    x = contacts.get(db, c.ledger, cid)
    try:
        d = contacts.draft(db, c.ledger, x, _invoice(db, c, invoice_id))
    except AccountingError as e:
        raise HTTPException(422, str(e)) from e
    return {**d, "can_send": mailer.configured()}


class EmailIn(BaseModel):
    to: str = Field(min_length=3, max_length=255)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=20000)
    invoice_id: int | None = None


@router.post("/{cid}/email")
def send_email(cid: int, body: EmailIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Send it; an invoice goes with its PDF. The address is kept on the contact."""
    from .invoices import render_pdf

    x = contacts.get(db, c.ledger, cid)
    to = body.to.strip()
    if not contacts.EMAIL.fullmatch(to):
        raise HTTPException(422, "Not an e-mail address")
    inv = _invoice(db, c, body.invoice_id)
    try:
        d = contacts.draft(db, c.ledger, x, inv)  # checks the invoice is theirs
        files = [(*render_pdf(db, c.ledger, inv, contacts.locale(x, c.ledger)), "application/pdf")] if inv else []
        mailer.send(to, body.subject.strip(), body.body, reply_to=d["reply_to"], sender_name=d["sender_name"],
                    attachments=files)
    except AccountingError as e:
        raise HTTPException(422, str(e)) from e
    except mailer.MailError as e:
        raise HTTPException(502, str(e)) from e
    if not x.email:
        x.email = to
    if inv is not None:
        inv.sent_at = utcnow()
    db.commit()
    log.info("e-mail sent to contact %s (invoice %s)", x.id, inv.id if inv else None)
    return {"ok": True, "sent_at": inv.sent_at if inv else utcnow()}
