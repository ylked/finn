"""Card payments announced by e-mail: the bank's notification becomes an entry on the card, to review.

    bank → (mail alias) → Resend → webhook: ``receive`` stores it, pending
                                 → worker:  ``process`` fetches the text, the AI reads it, ``book``

An e-mail belongs to the ledger whose setting ``card_mail`` = {"address", "account_id"} names one of its
recipients; the address is private, and what arrives on it can only add an entry to review. When the
statement is imported, its line links to the entry like to any quick entry.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from html.parser import HTMLParser

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import history, resend
from ..accounting import get_setting
from ..ai.card_mail import CardMail, read
from ..matching import similarity, tokens
from ..models import InboundEmail, JournalLine, Ledger, LedgerMember, Transaction
from . import quick

log = logging.getLogger(__name__)

MAX_AGE = dt.timedelta(days=10)  # an older date than this in the e-mail was misread
SAME_WITHIN = dt.timedelta(days=3)
_ADDRESS = re.compile(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+")


class CardMailError(ValueError):
    pass


# ----------------------------------------------------------------------------- settings
def validate_settings(db: Session, ledger: Ledger, value: dict | None) -> dict | None:
    if not value or not (value.get("address") or "").strip():
        return None
    address = str(value["address"]).strip().lower()
    if not _ADDRESS.fullmatch(address):
        raise CardMailError("This is not an e-mail address")
    other = _ledger_for(db, {address})
    if other is not None and other.id != ledger.id:
        raise CardMailError("This address is already used")
    try:
        acc = quick.payment_account(db, ledger, int(value.get("account_id")))
    except TypeError as e:
        raise CardMailError("Choose the card's account") from e
    return {"address": address, "account_id": acc.id}


def _ledger_for(db: Session, recipients: set[str]) -> Ledger | None:
    return next((x for x in db.scalars(select(Ledger).order_by(Ledger.id))
                 if (get_setting(x, "card_mail") or {}).get("address") in recipients), None)


# ----------------------------------------------------------------------------- reception
def _recipients(data: dict) -> set[str]:
    """Everyone it was sent to: behind an alias, "to" is the alias and "received_for" the final address."""
    found: set[str] = set()
    for field in ("to", "cc", "bcc", "received_for"):
        for x in data.get(field) or []:
            found |= {a.lower() for a in _ADDRESS.findall(str(x))}
    return found


def receive(db: Session, data: dict) -> bool:
    """Store an announced e-mail (once, however often it is announced). False: for no ledger."""
    ledger = _ledger_for(db, _recipients(data))
    if ledger is None:
        log.warning("e-mail %s is for no configured address", data.get("email_id"))
        return False
    db.execute(insert(InboundEmail).values(
        ledger_id=ledger.id, provider_id=str(data["email_id"]), sender=str(data.get("from") or "")[:320],
        subject=str(data.get("subject") or "")[:500],
    ).on_conflict_do_nothing(index_elements=["provider_id"]))
    return True


# ----------------------------------------------------------------------------- processing
class _Text(HTMLParser):
    SKIP = {"style", "script", "head", "title"}
    BLOCK = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        self.skipping += tag in self.SKIP
        self.out.append("\n" if tag in self.BLOCK else " " if tag == "td" else "")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.out.append(data)


def body_text(mail: dict) -> str:
    text = mail.get("text") or ""
    if not text.strip():
        p = _Text()
        p.feed(mail.get("html") or "")
        text = "".join(p.out)
    lines = (" ".join(ln.split()) for ln in text.replace("\x00", "").splitlines())
    return "\n".join(ln for ln in lines if ln)[:20_000]


def process(db: Session, mail: InboundEmail) -> None:
    """Read a pending e-mail and book it. Raises when it could not be read (the worker tries again)."""
    ledger = db.get(Ledger, mail.ledger_id)
    if mail.body is None:
        full = resend.received_email(mail.provider_id)
        mail.body = body_text(full)
        if (full.get("authentication") or {}).get("dmarc") == "fail":
            mail.status, mail.error = "ignored", "Expéditeur falsifié (DMARC) / forged sender (DMARC)"
            return
    found = read(mail.subject, mail.body, ledger.base_currency)
    mail.extracted = found.as_json()
    mail.error = None
    if found.kind == "other":
        mail.status = "ignored"
    elif found.currency != ledger.base_currency:
        # what the card is charged is only known from the statement, which will bring the entry
        mail.status = "ignored"
        mail.error = f"Montant en {found.currency} seulement / amount in {found.currency} only"
    else:
        mail.transaction_id = _book(db, ledger, mail, found).id
        mail.status = "booked"


def _book(db: Session, ledger: Ledger, mail: InboundEmail, found: CardMail) -> Transaction:
    conf = get_setting(ledger, "card_mail")
    if not conf:
        raise CardMailError("No card account is set for e-mails")
    received = mail.created_at.date()
    date = found.date if found.date and received - MAX_AGE <= found.date <= received + dt.timedelta(days=1) else received
    text = found.merchant or mail.subject or "Carte / card"
    refund = found.kind == "refund"
    amount = found.amount if refund else -found.amount
    known = _already_booked(db, ledger, conf["account_id"], amount, date, text)
    if known is not None:
        return known
    owner = db.scalar(select(LedgerMember.user_id).where(LedgerMember.ledger_id == ledger.id, LedgerMember.role == "owner")
                      .order_by(LedgerMember.user_id))
    tx, _ = quick.add(db, ledger, text=text, amount=found.amount, date=date, account_id=conf["account_id"],
                      income=refund, user_id=owner, actor="import")
    history.mark(db, tx, "import", f"E-mail : {mail.subject}"[:300])
    return tx


def _already_booked(db: Session, ledger: Ledger, account_id: int, amount, date: dt.date, text: str) -> Transaction | None:
    """The same payment already entered (dictated at the till, or on a statement that came first).
    An entry another e-mail made is another payment: two equal coffees stay two."""
    mailed = select(InboundEmail.transaction_id).where(InboundEmail.transaction_id.is_not(None))
    txs = db.scalars(
        select(Transaction).join(JournalLine)
        .where(Transaction.ledger_id == ledger.id, JournalLine.account_id == account_id, JournalLine.amount == amount,
               Transaction.source != "opening", Transaction.id.not_in(mailed),
               Transaction.date.between(date - SAME_WITHIN, date + SAME_WITHIN))
        .order_by(Transaction.id)).all()
    words = tokens(text)
    same = [tx for tx in txs if similarity(words, tokens(tx.description, tx.counterparty)) > 0]
    return min(same, key=lambda tx: abs((tx.date - date).days), default=None)
