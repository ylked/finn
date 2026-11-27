"""Swiss QR-bill (payment part) for the invoices the ledger sends.

Implements the Swiss Payment Standards' QR-bill data (version 0200): structured addresses (type S),
QR reference (QRR, with a QR-IBAN) or creditor reference (SCOR, ISO 11649, with a plain IBAN), and the
QR code (error correction M, Swiss cross in the middle).

The creditor (name, address, IBAN) comes from the ledger setting ``invoicing``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ..models import Ledger

ADDRESS_FIELDS = {"name": 70, "street": 70, "building": 16, "postcode": 16, "town": 35, "country": 2}


class QrBillError(ValueError):
    pass


# ----------------------------------------------------------------------------- IBAN and references
def clean(iban: str | None) -> str:
    return re.sub(r"\s", "", (iban or "")).upper()


def iban_valid(iban: str) -> bool:
    s = clean(iban)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", s):
        return False
    digits = "".join(str(int(ch, 36)) for ch in s[4:] + s[:4])
    return int(digits) % 97 == 1


def is_qr_iban(iban: str) -> bool:
    """A QR-IBAN (Swiss / Liechtenstein, institution id 30000-31999): payments must carry a QR reference."""
    s = clean(iban)
    return s[:2] in ("CH", "LI") and len(s) == 21 and s[4:9].isdigit() and 30000 <= int(s[4:9]) <= 31999


_MOD10 = (0, 9, 4, 6, 8, 2, 7, 1, 3, 5)


def mod10(digits: str) -> int:
    """Check digit of a QR reference (modulo 10, recursive)."""
    carry = 0
    for d in digits:
        carry = _MOD10[(carry + int(d)) % 10]
    return (10 - carry) % 10


def qr_reference(body: str) -> str:
    """27 digits: the body (digits only) zero-padded to 26, then its check digit."""
    digits = re.sub(r"\D", "", body)
    if not digits or len(digits) > 26:
        raise QrBillError("A QR reference needs 1 to 26 digits")
    digits = digits.zfill(26)
    return digits + str(mod10(digits))


def qr_reference_valid(ref: str) -> bool:
    s = re.sub(r"\s", "", ref or "")
    return bool(re.fullmatch(r"\d{27}", s)) and mod10(s[:26]) == int(s[26])


def creditor_reference(body: str) -> str:
    """ISO 11649 creditor reference: RF, two check digits, up to 21 letters or digits."""
    s = re.sub(r"[^0-9A-Z]", "", body.upper())
    if not s or len(s) > 21:
        raise QrBillError("A creditor reference needs 1 to 21 letters or digits")
    n = int("".join(str(int(ch, 36)) for ch in s + "RF00"))
    return f"RF{98 - n % 97:02d}{s}"


def creditor_reference_valid(ref: str) -> bool:
    s = re.sub(r"\s", "", ref or "").upper()
    if not re.fullmatch(r"RF\d{2}[0-9A-Z]{1,21}", s):
        return False
    return int("".join(str(int(ch, 36)) for ch in s[4:] + s[:4])) % 97 == 1


def reference_for(iban: str, number: str) -> tuple[str, str]:
    """(type, reference) for an invoice number: QRR with a QR-IBAN, SCOR otherwise."""
    if is_qr_iban(iban):
        return "QRR", qr_reference(number)
    return "SCOR", creditor_reference(number)


def fmt_iban(iban: str) -> str:
    s = clean(iban)
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


def fmt_reference(ref: str) -> str:
    s = re.sub(r"\s", "", ref or "")
    if s.upper().startswith("RF"):
        return " ".join(s[i:i + 4] for i in range(0, len(s), 4))
    head = len(s) % 5
    parts = ([s[:head]] if head else []) + [s[i:i + 5] for i in range(head, len(s), 5)]
    return " ".join(parts)


# ----------------------------------------------------------------------------- creditor (settings)
@dataclass
class Address:
    name: str
    street: str = ""
    building: str = ""
    postcode: str = ""
    town: str = ""
    country: str = "CH"

    def lines(self) -> list[str]:
        return ["S", self.name, self.street, self.building, self.postcode, self.town, self.country]


def validate_settings(cfg: dict) -> dict:
    """The ``invoicing`` setting, cleaned; raises QrBillError on what a bank would refuse."""
    out = {k: str(cfg.get(k) or "").strip() for k in ADDRESS_FIELDS}
    for k, n in ADDRESS_FIELDS.items():
        if len(out[k]) > n:
            raise QrBillError(f"{k}: {n} characters at most")
    out["country"] = (out["country"] or "CH").upper()
    if not re.fullmatch(r"[A-Z]{2}", out["country"]):
        raise QrBillError("country: a two-letter code (CH)")
    iban = clean(cfg.get("iban"))
    if iban and (not iban_valid(iban) or iban[:2] not in ("CH", "LI")):
        raise QrBillError("iban: not a valid Swiss IBAN or QR-IBAN")
    out["iban"] = iban
    # how people can pay me without an invoice, and where they answer
    twint = re.sub(r"[\s.\-/]", "", str(cfg.get("twint") or ""))
    if twint and not re.fullmatch(r"(\+41|0041|0)7\d{8}", twint):
        raise QrBillError("twint: a Swiss mobile number (079 123 45 67)")
    out["twint"] = str(cfg.get("twint") or "").strip()
    email = str(cfg.get("email") or "").strip()
    if email and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", email):
        raise QrBillError("email: not an e-mail address")
    out["email"] = email
    try:
        out["due_days"] = max(0, min(365, int(cfg.get("due_days") or 30)))
    except (TypeError, ValueError):
        raise QrBillError("due_days: a number of days") from None
    return out


def creditor(ledger: Ledger) -> tuple[str, Address]:
    """(IBAN, address) from the settings; raises QrBillError while incomplete."""
    cfg = (ledger.settings or {}).get("invoicing") or {}
    missing = [k for k in ("iban", "name", "postcode", "town") if not str(cfg.get(k) or "").strip()]
    if missing:
        raise QrBillError("Invoicing settings incomplete / paramètres de facturation incomplets: " + ", ".join(missing))
    return clean(cfg["iban"]), Address(**{k: str(cfg.get(k) or "").strip() for k in ADDRESS_FIELDS})


# ----------------------------------------------------------------------------- payload and code
def payload(iban: str, cred: Address, amount: Decimal | None, currency: str, ref_type: str, reference: str,
            message: str = "", debtor: Address | None = None) -> str:
    if ref_type == "QRR" and not (is_qr_iban(iban) and qr_reference_valid(reference)):
        raise QrBillError("A QR reference needs a QR-IBAN")
    if ref_type == "SCOR" and (is_qr_iban(iban) or not creditor_reference_valid(reference)):
        raise QrBillError("A creditor reference needs a plain IBAN")
    if currency not in ("CHF", "EUR"):
        raise QrBillError("QR-bills are in CHF or EUR")
    if amount is not None and not (Decimal("0.01") <= amount <= Decimal("999999999.99")):
        raise QrBillError("Amount out of range")
    fields = [
        "SPC", "0200", "1",
        clean(iban), *cred.lines(),
        *[""] * 7,  # ultimate creditor: reserved
        f"{amount:.2f}" if amount is not None else "", currency,
        *(debtor.lines() if debtor else [""] * 7),
        ref_type, re.sub(r"\s", "", reference),
        message[:140], "EPD",
    ]
    text = "\r\n".join(fields)
    if len(text) > 997:
        raise QrBillError("Too much data for a QR-bill")
    return text


def qr_svg(data: str) -> str:
    """The Swiss QR code as SVG (46 mm, Swiss cross 7 mm in the middle)."""
    import segno

    qr = segno.make(data, error="m", boost_error=False, micro=False, encoding="utf-8")
    rows = [list(r) for r in qr.matrix]
    n = len(rows)
    path = "".join(f"M{x},{y}h1v1h-1z" for y, row in enumerate(rows) for x, v in enumerate(row) if v)
    # Swiss cross: 7 mm white square, 6 mm black square, white cross (flag proportions), on a 46 mm code
    u = n / 46
    c = n / 2
    w, b = 7 * u, 6 * u
    arm, length = b * 6 / 32, b * 20 / 32
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" width="46mm" height="46mm" '
        f'shape-rendering="crispEdges">'
        f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{path}" fill="#000"/>'
        f'<rect x="{c - w / 2:.3f}" y="{c - w / 2:.3f}" width="{w:.3f}" height="{w:.3f}" fill="#fff"/>'
        f'<rect x="{c - b / 2:.3f}" y="{c - b / 2:.3f}" width="{b:.3f}" height="{b:.3f}" fill="#000"/>'
        f'<rect x="{c - arm / 2:.3f}" y="{c - length / 2:.3f}" width="{arm:.3f}" height="{length:.3f}" fill="#fff"/>'
        f'<rect x="{c - length / 2:.3f}" y="{c - arm / 2:.3f}" width="{length:.3f}" height="{arm:.3f}" fill="#fff"/>'
        "</svg>"
    )


def decode_payload(text: str) -> dict:
    """The fields of a QR-bill payload (tests, debugging)."""
    f = text.split("\r\n")
    return {"iban": f[3], "creditor": f[4:11], "amount": f[18], "currency": f[19], "debtor": f[20:27],
            "ref_type": f[27], "reference": f[28], "message": f[29], "trailer": f[30]}
