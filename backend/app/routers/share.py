"""The page shared with a person (/s/<token>): no login, only what concerns them.

What they see: the balance between us, what is still open (with the receipts of what they owe), each
settlement with the items it cleared and what paid them, their invoices with the QR-bill (and PDF) and
what each covers, how to pay without an invoice (TWINT, IBAN), and every entry on their account. A token is 32 random characters; disabling or
renewing it in the app makes the old link stop working at once."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, HTMLResponse, Response
from sqlalchemy.orm import Session

from ..accounting import AccountingError
from ..books import contacts
from ..db import get_db
from ..models import Invoice, Ledger
from ..reports.render import _env, fmt_date, money

router = APIRouter(include_in_schema=False)

HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
}

LABELS = {
    "fr": {"title": "Décompte", "for": "pour", "owes": "Vous devez", "owed": "{me} vous doit", "even": "Tout est réglé",
           "to": "à", "invoices": "Factures", "invoice": "Facture", "issued": "du", "due": "à payer d’ici le",
           "remaining": "Reste à payer", "paid": "Payée", "pdf": "Télécharger le PDF", "account": "IBAN",
           "reference": "Référence", "payable_to": "En faveur de", "amount": "Montant",
           "pay": "Comment payer", "pay_help": "Pour régler le solde sans facture :", "twint": "TWINT",
           "history": "Historique", "date": "Date", "description": "Description", "balance": "Solde",
           "sign_help": "+ ce que vous devez (dépense avancée, facture) · − ce que vous avez payé ou ce qui vous est dû", "settled": "réglé", "partial": "en partie réglé",
           "invoiced": "facturé", "open": "ouvert", "empty": "Aucune écriture.", "private":
           "Page personnelle : le lien suffit pour la voir, ne le transmettez pas.", "updated": "État au",
           "scan": "Scannez avec l’app de votre banque", "contact": "Une question ?",
           "still_open": "À régler", "nothing_open": "Rien n’est ouvert.", "settlements": "Réglé",
           "owed_items": "Dû", "settled_by": "Réglé par", "covers": "Cette facture couvre", "payments": "Paiements",
           "left": "Reste", "receipt": "Justificatif", "open_help": "Ce qui n’est pas encore réglé, avec les justificatifs."},
    "en": {"title": "Statement", "for": "for", "owes": "You owe", "owed": "{me} owes you", "even": "All settled",
           "to": "to", "invoices": "Invoices", "invoice": "Invoice", "issued": "of", "due": "due by",
           "remaining": "Left to pay", "paid": "Paid", "pdf": "Download the PDF", "account": "IBAN",
           "reference": "Reference", "payable_to": "Payable to", "amount": "Amount",
           "pay": "How to pay", "pay_help": "To settle the balance without an invoice:", "twint": "TWINT",
           "history": "History", "date": "Date", "description": "Description", "balance": "Balance",
           "sign_help": "+ what you owe (an advance, an invoice) · − what you paid or what is owed to you", "settled": "settled", "partial": "partly settled",
           "invoiced": "invoiced", "open": "open", "empty": "No entries.", "private":
           "Personal page: anyone with the link can see it, do not pass it on.", "updated": "As of",
           "scan": "Scan with your banking app", "contact": "A question?",
           "still_open": "Still open", "nothing_open": "Nothing is open.", "settlements": "Settled",
           "owed_items": "Owed", "settled_by": "Settled by", "covers": "This invoice covers", "payments": "Payments",
           "left": "Left", "receipt": "Receipt", "open_help": "What is not settled yet, with the receipts."},
}

NOT_FOUND = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
             "<title>Finn</title><body style='font-family:system-ui;padding:2rem'>"
             "<p>Ce lien n’est plus valable. / This link is no longer valid.</p>")


def _contact(db: Session, token: str):
    c = contacts.by_token(db, token)
    if c is None or not c.account.is_active:
        return None
    return c


@router.get("/s/{token}")
def page(token: str, db: Session = Depends(get_db)):
    import datetime as dt

    c = _contact(db, token)
    if c is None:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=HEADERS)
    ledger = db.get(Ledger, c.ledger_id)
    lang = contacts.locale(c, ledger)
    data = contacts.statement(db, ledger, c)
    html = _env.get_template("share.html").render(
        t=LABELS[lang], d=data, lang=lang, money=money, date=lambda x: fmt_date(x, lang), token=token,
        me=data["pay"]["name"] or ledger.name, today=dt.date.today())
    return HTMLResponse(html, headers=HEADERS)


@router.get("/s/{token}/invoices/{iid}.pdf")
def invoice_pdf(token: str, iid: int, db: Session = Depends(get_db)):
    from .invoices import render_pdf

    c = _contact(db, token)
    inv = db.get(Invoice, iid)
    if c is None or inv is None or inv.direction != "out" or inv.party_account_id != c.account_id \
            or inv.status == "draft":
        return HTMLResponse(NOT_FOUND, status_code=404, headers=HEADERS)
    ledger = db.get(Ledger, c.ledger_id)
    try:
        name, content = render_pdf(db, ledger, inv, contacts.locale(c, ledger))
    except AccountingError:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=HEADERS)
    return Response(content, media_type="application/pdf",
                    headers={**HEADERS, "Content-Disposition": f'inline; filename="{name}"'})


@router.get("/s/{token}/documents/{rid}")
def document(token: str, rid: int, db: Session = Depends(get_db)):
    """A receipt of an entry they still owe (the page links only those)."""
    c = _contact(db, token)
    r = contacts.shared_document(db, db.get(Ledger, c.ledger_id), c, rid) if c else None
    if r is None:
        return HTMLResponse(NOT_FOUND, status_code=404, headers=HEADERS)
    return FileResponse(r.storage_path, media_type=r.mime_type, filename=r.filename,
                        content_disposition_type="inline", headers=HEADERS)
