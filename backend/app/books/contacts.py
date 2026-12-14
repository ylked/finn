"""People and organisations behind the receivable accounts: details, shared page, e-mails.

One running account per person (kind ``receivable``, under 1100): what they owe me is positive, what I
owe them negative; the balance sheet shows a balance in their favour among the debts. The contact holds
what the books do not: whether it is a person or an organisation, address (for the QR-bill's debtor),
e-mail, phone, their IBAN, language, and the token of the page shared with them (``/s/<token>``), where
they see the balance, what is still open (with its receipts), what settled what, the invoices with their
QR-bill, how to pay, and every entry on their account.
"""

from __future__ import annotations

import datetime as dt
import re
import secrets
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..accounting import AccountingError, create_person_account
from ..config import get_settings
from ..models import Account, Contact, Invoice, Ledger, Receipt, utcnow
from . import qrbill
from .errors import NotFound

ZERO = Decimal(0)
FIELDS = {"street": 70, "building": 16, "postcode": 16, "town": 35, "email": 255, "phone": 40, "iban": 34,
          "notes": 4000}
EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
LOCALES = ("fr", "en")


def ensure(db: Session, acc: Account) -> Contact:
    """The contact of a person's account, created on first use."""
    if acc.kind != "receivable" or acc.is_group:
        raise AccountingError("Contacts belong to people's accounts (receivable)")
    c = db.scalar(select(Contact).where(Contact.account_id == acc.id))
    if c is None:
        c = Contact(ledger_id=acc.ledger_id, account_id=acc.id, account=acc)
        db.add(c)
        db.flush()
    return c


def ensure_all(db: Session, ledger_id: int) -> list[Contact]:
    accs = db.scalars(select(Account).where(Account.ledger_id == ledger_id, Account.kind == "receivable",
                                            Account.is_group.is_(False)).order_by(Account.code)).all()
    return [ensure(db, a) for a in accs]


def get(db: Session, ledger: Ledger, contact_id: int) -> Contact:
    c = db.get(Contact, contact_id)
    if c is None or c.ledger_id != ledger.id:
        raise NotFound("Contact not found")
    return c


def of_account(db: Session, account_id: int | None) -> Contact | None:
    return db.scalar(select(Contact).where(Contact.account_id == account_id)) if account_id else None


def create(db: Session, ledger: Ledger, name: str, data: dict) -> Contact:
    c = ensure(db, create_person_account(db, ledger.id, name.strip()))
    update(db, c, data)
    return c


def update(db: Session, c: Contact, data: dict) -> None:
    """Change the details; raises AccountingError on what cannot be stored or used."""
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name or len(name) > 70:  # it is printed as the QR-bill's debtor: 70 characters at most
            raise AccountingError("name: 1 to 70 characters")
        c.account.name = name
    if "kind" in data:
        if data["kind"] not in ("person", "organisation"):
            raise AccountingError("kind: person or organisation")
        c.kind = data["kind"]
    for k, n in FIELDS.items():
        if k in data:
            v = (str(data[k]).strip() if data[k] is not None else "") or None
            if v and len(v) > n:
                raise AccountingError(f"{k}: {n} characters at most")
            setattr(c, k, v)
    if "country" in data:
        country = (data["country"] or "CH").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise AccountingError("country: a two-letter code (CH)")
        c.country = country
    if "locale" in data:
        if data["locale"] not in (None, *LOCALES):
            raise AccountingError("locale: fr or en")
        c.locale = data["locale"]
    if c.email and not EMAIL.fullmatch(c.email):
        raise AccountingError("email: not an e-mail address")
    if c.iban:
        c.iban = qrbill.clean(c.iban)
        if not qrbill.iban_valid(c.iban):
            raise AccountingError("iban: not a valid IBAN")
    db.flush()


def debtor(c: Contact | None) -> qrbill.Address | None:
    """The QR-bill debtor, when the address is complete enough for a bank (name, postcode, town)."""
    if c is None or not (c.postcode and c.town):
        return None
    return qrbill.Address(name=c.account.name[:70], street=c.street or "", building=c.building or "",
                          postcode=c.postcode, town=c.town, country=c.country or "CH")


def address_lines(c: Contact | None) -> list[str]:
    if c is None:
        return []
    street = " ".join(x for x in (c.street, c.building) if x)
    town = " ".join(x for x in (c.postcode, c.town) if x)
    country = c.country if c.country and c.country != "CH" else ""
    return [x for x in (street, town, country) if x]


# ----------------------------------------------------------------------------- shared page
def share(db: Session, c: Contact) -> str:
    """A new link (the previous one stops working)."""
    c.share_token = secrets.token_urlsafe(24)
    c.shared_at = utcnow()
    db.flush()
    return c.share_token


def unshare(db: Session, c: Contact) -> None:
    c.share_token, c.shared_at = None, None
    db.flush()


def share_url(c: Contact) -> str | None:
    return f"{get_settings().app_base_url.rstrip('/')}/s/{c.share_token}" if c.share_token else None


def by_token(db: Session, token: str) -> Contact | None:
    if not token or len(token) > 64:
        return None
    return db.scalar(select(Contact).where(Contact.share_token == token))


def locale(c: Contact, ledger: Ledger) -> str:
    lang = c.locale or ledger.locale or "fr"
    return lang if lang in LOCALES else "fr"


# ----------------------------------------------------------------------------- what they see
# documents they may open on their page: the proof of what they still owe (not my proofs of payment)
SHARED_DOC_KINDS = ("receipt", "invoice", "other")


def _still_owed(view: dict) -> list[dict]:
    """Lines on their account they still owe: open, in a partly settled match, or on an open invoice."""
    lines = [*view["open"], *(ln for m in view["partial"] for ln in m["lines"]),
             *(ln for i in view["invoices"] if i["status"] == "open" for ln in i["lines"])]
    return [ln for ln in lines if ln["amount"] > 0]


def _documents(db: Session, ledger: Ledger, view: dict) -> dict[int, list[Receipt]]:
    """The documents of the entries they still owe, per entry."""
    tx_ids = {ln["transaction_id"] for ln in _still_owed(view)}
    docs: dict[int, list[Receipt]] = {}
    for r in db.scalars(select(Receipt).where(Receipt.ledger_id == ledger.id, Receipt.transaction_id.in_(tx_ids or {0}),
                                              Receipt.kind.in_(SHARED_DOC_KINDS)).order_by(Receipt.id)):
        docs.setdefault(r.transaction_id, []).append(r)
    return docs


def shared_document(db: Session, ledger: Ledger, c: Contact, rid: int) -> Receipt | None:
    """A document their page links to, or None: only those of entries they still owe."""
    from . import openitems

    docs = _documents(db, ledger, openitems.items(db, ledger, c.account_id))
    return next((r for rs in docs.values() for r in rs if r.id == rid), None)


def statement(db: Session, ledger: Ledger, c: Contact) -> dict:
    """What their page shows, from my side (+ they owe me, - I owe them), grouped as in the app:
    what is still open (with its receipts), each settlement with the items it cleared and what paid
    them, their invoices with what each covers, and the whole history."""
    from . import invoices as inv_svc
    from . import openitems

    acc = c.account
    view = openitems.items(db, ledger, acc.id)
    docs = _documents(db, ledger, view)
    owed = {ln["line_id"] for ln in _still_owed(view)}

    def item(ln: dict) -> dict:
        shown = docs.get(ln["transaction_id"], []) if ln["line_id"] in owed else []
        return {**ln, "documents": [{"id": r.id, "filename": r.filename} for r in shown]}

    def group(lines: list[dict]) -> dict:
        """Items (what was owed) and what settled them; one side may be mine (I owed them)."""
        lines = sorted(lines, key=lambda x: (x["date"], x["line_id"]))
        return {"items": [item(ln) for ln in lines if ln["amount"] > 0],
                "payments": [item(ln) for ln in lines if ln["amount"] < 0]}

    status: dict[int, str] = {}
    for m in view["settled"]:
        for ln in m["lines"]:
            status[ln["line_id"]] = "settled"
    for m in view["partial"]:
        for ln in m["lines"]:
            status[ln["line_id"]] = "partial"
    numbers = {i["invoice_id"]: i for i in view["invoices"]}
    for i in view["invoices"]:
        for ln in i["lines"]:
            status[ln["line_id"]] = "paid" if i["status"] == "paid" else "invoiced"
    lines = sorted([*view["open"], *(ln for m in view["partial"] + view["settled"] for ln in m["lines"]),
                    *(ln for i in view["invoices"] for ln in i["lines"])],
                   key=lambda x: (x["date"], x["transaction_id"], x["line_id"]))
    inv_of = {ln["line_id"]: i["number"] for i in view["invoices"] for ln in i["lines"]}
    running = ZERO
    history = []
    for ln in lines:
        running += ln["amount"]
        history.append({"date": ln["date"], "description": ln["description"], "memo": ln["memo"],
                        "amount": ln["amount"], "balance": running, "status": status.get(ln["line_id"], "open"),
                        "invoice": inv_of.get(ln["line_id"])})
    invs = db.scalars(select(Invoice).where(Invoice.ledger_id == ledger.id, Invoice.direction == "out",
                                            Invoice.party_account_id == acc.id, Invoice.status != "draft")
                      .order_by(Invoice.issue_date.desc(), Invoice.id.desc())).all()
    invoices = []
    for inv in invs:
        seen = numbers.get(inv.id, {})
        entry = {"id": inv.id, "number": inv.number, "description": inv.description, "issue_date": inv.issue_date,
                 "due_date": inv.due_date, "amount": inv.amount, "status": inv.status, "currency": inv.currency,
                 "remaining": seen.get("open", ZERO), "bill": None, **group(seen.get("lines", []))}
        if inv.status == "open":
            try:
                entry["bill"] = inv_svc.qr_bill(db, ledger, inv)
            except AccountingError:
                pass
        invoices.append(entry)
    return {"name": acc.name, "balance": view["balance"], "currency": acc.currency, "history": history,
            "open": [item(ln) for ln in sorted(view["open"], key=lambda x: (x["date"], x["line_id"]), reverse=True)],
            "partial": [{"date": m["date"], "open": m["open"], **group(m["lines"])} for m in view["partial"]],
            "settled": [{"date": m["date"], **group(m["lines"])} for m in view["settled"]],
            "invoices": invoices, "pay": payment_info(ledger, acc)}


def payment_info(ledger: Ledger, acc: Account) -> dict:
    """How to pay me without an invoice: TWINT, or the IBAN (a QR-IBAN only takes QR references)."""
    cfg = (ledger.settings or {}).get("invoicing") or {}
    iban = qrbill.clean(cfg.get("iban"))
    me = str(cfg.get("name") or "").strip()
    return {"name": me, "twint": str(cfg.get("twint") or "").strip() or None,
            "iban": qrbill.fmt_iban(iban) if iban and not qrbill.is_qr_iban(iban) else None,
            "town": " ".join(x for x in (str(cfg.get("postcode") or ""), str(cfg.get("town") or "")) if x).strip(),
            "email": str(cfg.get("email") or "").strip() or None}


# ----------------------------------------------------------------------------- e-mails
def _money(v: Decimal) -> str:
    return f"{v:,.2f}".replace(",", "’")


def _date(d: dt.date | None) -> str:
    return d.strftime("%d.%m.%Y") if d else ""


TEXT = {
    "fr": {
        "hello": "Bonjour {n},",
        "inv_subject": "Facture {num}{desc} · {me}",
        "inv_body": "Voici la facture {num}{desc} : {ccy} {amount}{due}.",
        "due": ", à payer d’ici le {d}",
        "pay": "Paiement",
        "iban": "IBAN : {v}", "ref": "Référence : {v}", "to": "En faveur de : {v}", "twint": "TWINT : {v}",
        "pdf": "La facture avec sa QR-facture est jointe en PDF.",
        "link": "Détail, QR-facture et historique : {v}",
        "bal_subject": "Décompte · {me}",
        "owes": "D’après mes comptes, il reste {ccy} {v} à me rembourser.",
        "owed": "D’après mes comptes, je dois encore {ccy} {v}, que je rembourse prochainement.",
        "even": "D’après mes comptes, tout est réglé entre nous.",
        "thanks": "Merci et à bientôt,",
    },
    "en": {
        "hello": "Hello {n},",
        "inv_subject": "Invoice {num}{desc} · {me}",
        "inv_body": "Here is invoice {num}{desc}: {ccy} {amount}{due}.",
        "due": ", due by {d}",
        "pay": "Payment",
        "iban": "IBAN: {v}", "ref": "Reference: {v}", "to": "Payable to: {v}", "twint": "TWINT: {v}",
        "pdf": "The invoice with its QR-bill is attached as a PDF.",
        "link": "Details, QR-bill and history: {v}",
        "bal_subject": "Statement · {me}",
        "owes": "According to my books, {ccy} {v} is left to pay back.",
        "owed": "According to my books, I still owe you {ccy} {v}: I will pay it back soon.",
        "even": "According to my books, we are all square.",
        "thanks": "Thanks,",
    },
}


def draft(db: Session, ledger: Ledger, c: Contact, inv: Invoice | None = None) -> dict:
    """The e-mail to send them (to edit before sending): an invoice, or the balance between us."""
    from . import invoices as inv_svc
    from . import openitems

    t = TEXT[locale(c, ledger)]
    pay = payment_info(ledger, c.account)
    me = pay["name"] or ledger.name
    first = c.account.name.split()[0] if c.kind == "person" else c.account.name
    body = [t["hello"].format(n=first), ""]
    if inv is not None:
        if inv.direction != "out" or inv.party_account_id != c.account_id:
            raise AccountingError("This invoice is not addressed to them")
        bill = inv_svc.qr_bill(db, ledger, inv)
        desc = f" ({inv.description})" if inv.description else ""
        subject = t["inv_subject"].format(num=inv.number, desc=desc, me=me)
        body += [t["inv_body"].format(num=inv.number, desc=desc, ccy=inv.currency, amount=_money(bill["amount"] or ZERO),
                                      due=t["due"].format(d=_date(inv.due_date)) if inv.due_date else ""), "",
                 t["pay"], t["iban"].format(v=bill["iban"]), t["ref"].format(v=bill["reference"]),
                 t["to"].format(v=", ".join(x for x in (me, pay["town"]) if x))]
        if pay["twint"]:
            body.append(t["twint"].format(v=pay["twint"]))
        body += ["", t["pdf"]]
    else:
        bal = openitems.items(db, ledger, c.account_id)["balance"]
        subject = t["bal_subject"].format(me=me)
        ccy = c.account.currency
        if bal > 0:
            body.append(t["owes"].format(ccy=ccy, v=_money(bal)))
            if pay["iban"] or pay["twint"]:
                body += ["", t["pay"]]
                if pay["iban"]:
                    body += [t["iban"].format(v=pay["iban"]), t["to"].format(v=", ".join(x for x in (me, pay["town"]) if x))]
                if pay["twint"]:
                    body.append(t["twint"].format(v=pay["twint"]))
        else:
            body.append(t["owed"].format(ccy=ccy, v=_money(-bal)) if bal < 0 else t["even"])
    if c.share_token:
        body += ["", t["link"].format(v=share_url(c))]
    body += ["", t["thanks"], me]
    return {"to": c.email or "", "subject": subject, "body": "\n".join(body), "reply_to": pay["email"],
            "sender_name": me, "attach": inv.number if inv is not None else None}
