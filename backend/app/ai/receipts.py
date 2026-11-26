"""Receipt reading (vision model) and matching to booked transactions."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import logging
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..accounting import PAYMENT_KINDS, AccountingError, LineIn, get_setting, q, set_lines
from ..config import get_settings
from ..matching import receipt_candidates
from ..models import Account, Ledger, Receipt, Transaction
from .client import AIError, chat_json

log = logging.getLogger(__name__)

try:  # HEIC support (iPhone photos)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except Exception:  # pragma: no cover
    pass

MAX_SIDE = 1600


def _image_to_jpeg_b64(img: Image.Image) -> str:
    img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


_PDFIUM_LOCK = threading.Lock()


def file_to_images(path: Path, mime: str) -> list[str]:
    """Return base64 JPEGs (max 3 pages for PDFs)."""
    if mime == "application/pdf" or path.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium

        # PDFium is not thread-safe: the worker extracts several receipts in parallel threads, and
        # concurrent calls fail with "Data format error" (or worse). Render one document at a time.
        with _PDFIUM_LOCK:
            pdf = pdfium.PdfDocument(str(path))
            try:
                pages = [pdf[i].render(scale=2).to_pil() for i in range(min(len(pdf), 3))]
            finally:
                pdf.close()
        return [_image_to_jpeg_b64(img) for img in pages]
    with Image.open(path) as img:
        return [_image_to_jpeg_b64(img)]


PROMPT = """Read this receipt / invoice and return JSON only:
{{"merchant": str, "date": "YYYY-MM-DD", "total": number (total paid, positive), "currency": "ISO code",
"payment_method": str|null, "items": [{{"description": str, "amount": number}}],
"splits": [{{"account_code": str, "amount": number, "label": str}}],
"confidence": 0..1}}
"splits" distributes the TOTAL over expense accounts from this chart (amounts must sum to total, \
use a single split when everything belongs to one category): {chart}
Default currency if not printed: {ccy}."""


def extract(db: Session, receipt: Receipt) -> dict:
    s = get_settings()
    ledger = db.get(Ledger, receipt.ledger_id)
    accounts = db.scalars(
        select(Account).where(
            Account.ledger_id == receipt.ledger_id,
            Account.is_group.is_(False),
            Account.is_active,
            Account.type.in_(["expense", "asset"]),
            Account.kind.in_(["other", "receivable"]),
        )
    ).all()
    chart = json.dumps([{"code": a.code, "name": a.name} for a in accounts], ensure_ascii=False)
    images = file_to_images(Path(receipt.storage_path), receipt.mime_type)
    content: list[dict] = [{"type": "text", "text": PROMPT.format(chart=chart, ccy=ledger.base_currency)}]
    for b64 in images:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    data = chat_json(s.ai_vision_model, [{"role": "user", "content": content}])
    # normalise
    try:
        data["total"] = str(q(data.get("total")))
    except (InvalidOperation, TypeError, ValueError) as e:
        raise AIError("Receipt total not readable") from e
    valid_codes = {a.code for a in accounts}
    splits = []
    for sp in data.get("splits") or []:
        try:
            if sp.get("account_code") in valid_codes and q(sp.get("amount")) != 0:
                splits.append({"account_code": sp["account_code"], "amount": str(q(sp["amount"])),
                               "label": str(sp.get("label") or "")[:200]})
        except (InvalidOperation, TypeError, ValueError):
            continue
    if splits and sum(Decimal(s_["amount"]) for s_ in splits) != Decimal(data["total"]):
        # fix rounding on the largest split, drop if far off
        diff = Decimal(data["total"]) - sum(Decimal(s_["amount"]) for s_ in splits)
        if abs(diff) <= Decimal("0.05"):
            big = max(splits, key=lambda s_: abs(Decimal(s_["amount"])))
            big["amount"] = str(Decimal(big["amount"]) + diff)
        else:
            splits = []
    data["splits"] = splits
    data["currency"] = (data.get("currency") or ledger.base_currency).upper()[:3]
    return data


INVOICE_PROMPT = """Read this invoice / bill (possibly with a Swiss QR payment slip) and return JSON only:
{{"issuer": str (who must be paid: company or person, short commercial name), "number": str|null (invoice number),
"issue_date": "YYYY-MM-DD"|null, "due_date": "YYYY-MM-DD"|null (payment deadline; compute it from the payment
terms, e.g. "30 days net", when only those are printed), "total": number (amount to pay, positive),
"currency": "ISO code", "iban": str|null (creditor account / QR-IBAN of the payment slip),
"reference": str|null (payment reference of the QR slip or BVR, as printed), "website": str|null (issuer web domain),
"account_code": str (the expense account from this chart the invoice belongs to), "description": str (what is billed,
a few words), "confidence": 0..1}}
Chart: {chart}
Default currency if not printed: {ccy}."""


def _date(v) -> str | None:
    try:
        return dt.date.fromisoformat(str(v)[:10]).isoformat() if v else None
    except ValueError:
        return None


def extract_invoice(db: Session, receipt: Receipt) -> dict:
    s = get_settings()
    ledger = db.get(Ledger, receipt.ledger_id)
    accounts = db.scalars(
        select(Account).where(Account.ledger_id == receipt.ledger_id, Account.is_group.is_(False), Account.is_active,
                              Account.type == "expense")
    ).all()
    chart = json.dumps([{"code": a.code, "name": a.name} for a in accounts], ensure_ascii=False)
    images = file_to_images(Path(receipt.storage_path), receipt.mime_type)
    content: list[dict] = [{"type": "text", "text": INVOICE_PROMPT.format(chart=chart, ccy=ledger.base_currency)}]
    for b64 in images:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    data = chat_json(s.ai_vision_model, [{"role": "user", "content": content}])
    try:
        total = q(data.get("total"))
    except (InvalidOperation, TypeError, ValueError) as e:
        raise AIError("Invoice amount not readable") from e
    code = str(data.get("account_code") or "")
    txt = lambda k, n: (str(data.get(k)).strip()[:n] or None) if data.get(k) else None  # noqa: E731
    return {
        "issuer": txt("issuer", 255),
        "number": txt("number", 100),
        "issue_date": _date(data.get("issue_date")),
        "due_date": _date(data.get("due_date")),
        "total": str(abs(total)),
        "currency": (str(data.get("currency") or "") or ledger.base_currency).upper()[:3],
        "iban": txt("iban", 34),
        "reference": txt("reference", 64),
        "website": txt("website", 253),
        "account_code": code if code in {a.code for a in accounts} else None,
        "description": txt("description", 500),
        "confidence": data.get("confidence"),
    }


def apply_receipt_to_transaction(db: Session, receipt: Receipt, tx: Transaction, *, force: bool = False) -> bool:
    """Attach receipt and, if the transaction is not confirmed yet, apply the receipt's splits
    (ventilation) on the non-payment side. Returns True if lines were changed."""
    receipt.transaction_id = tx.id
    receipt.status = "matched"
    splits = (receipt.extracted or {}).get("splits") or []
    if not splits or (tx.state == "confirmed" and not force):
        return False
    pay_lines = [ln for ln in tx.lines if ln.account.kind in PAYMENT_KINDS or ln.bank_entry_id]
    if len(pay_lines) != 1:
        return False
    pay = pay_lines[0]
    total = -pay.amount  # positive for a purchase
    if total < 0:
        # money in (payslip, refund, reimbursement): the document is attached, the categories are not touched —
        # a receipt reader spreads amounts over expense categories, which says nothing about income
        return False
    split_total = sum(Decimal(s["amount"]) for s in splits)
    if abs(split_total) != abs(total):
        return False
    sign = 1 if total > 0 else -1
    codes = {s["account_code"] for s in splits}
    accs = {a.code: a for a in db.scalars(
        select(Account).where(Account.ledger_id == tx.ledger_id, Account.code.in_(codes)))}
    from ..history import mark

    mark(db, tx, "receipt" if not force else None, f"Justificatif / receipt: {(receipt.extracted or {}).get('merchant') or receipt.filename}")
    lines = [LineIn(pay.account_id, pay.amount, pay.memo, pay.orig_amount, pay.orig_currency, pay.bank_entry_id)]
    for s in splits:
        acc = accs.get(s["account_code"])
        if acc is None:
            return False
        lines.append(LineIn(acc.id, sign * abs(Decimal(s["amount"])), s.get("label") or None))
    try:
        set_lines(db, tx, lines)
    except AccountingError:
        return False
    tx.state = "auto" if not force else tx.state
    merchant = (receipt.extracted or {}).get("merchant")
    tx.ai_reason = f"Reçu / receipt: {merchant or receipt.filename}"
    if merchant and not tx.counterparty:
        tx.counterparty = str(merchant)[:255]
    return True


def try_match(db: Session, receipt: Receipt) -> Transaction | None:
    ledger = db.get(Ledger, receipt.ledger_id)
    if not get_setting(ledger, "auto_match", True):
        return None
    tol = int(get_setting(ledger, "match_tolerance_days", 7))
    cands = receipt_candidates(db, receipt, tol, limit=2)
    if not cands:
        return None
    apply_receipt_to_transaction(db, receipt, cands[0])
    return cands[0]


def rematch_unmatched(db: Session, ledger_id: int) -> int:
    n = 0
    for r in db.scalars(select(Receipt).where(Receipt.ledger_id == ledger_id, Receipt.status == "unmatched")):
        if try_match(db, r):
            n += 1
    return n
