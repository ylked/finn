"""Generic CSV importer with a configurable column mapping (bank or credit card exports).

Sign convention of the produced entries (same as camt): + money in, - money out, seen
from the account holder. For a credit card, a purchase is money out (negative) and a
payment to the card is money in (positive). Most card exports list purchases as positive
amounts, hence the ``invert_sign`` option.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

from .camt053 import ParsedEntry


class CsvMapping(BaseModel):
    delimiter: str = "auto"
    encoding: str = "auto"
    skip_rows: int = 0  # lines to skip before the header row
    has_header: bool = True
    date_column: str = ""
    date_format: str = "%d.%m.%Y"
    value_date_column: str | None = None
    description_columns: list[str] = Field(default_factory=list)
    counterparty_column: str | None = None
    amount_mode: str = "single"  # single | debit_credit
    amount_column: str | None = None
    debit_column: str | None = None  # money out column; an opposite-signed value is a refund
    credit_column: str | None = None  # money in column (positive numbers)
    invert_sign: bool = False
    decimal_separator: str = "."
    currency_column: str | None = None
    orig_amount_column: str | None = None
    orig_currency_column: str | None = None
    reference_column: str | None = None
    # the account's balance after each row: gives the statement's opening and closing balances (so the
    # books can be checked against them) and shows rows missing from the file or not imported
    balance_column: str | None = None


class CsvError(ValueError):
    pass


def decode(content: bytes, encoding: str = "auto") -> str:
    if encoding != "auto":
        return content.decode(encoding)
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    raise CsvError("Unable to decode file")


def _rows(text: str, m: CsvMapping) -> tuple[list[str], list[list[str]]]:
    lines = text.splitlines()[m.skip_rows :]
    body = "\n".join(lines)
    delim = m.delimiter
    if delim == "auto":
        sample = "\n".join(lines[:20])
        try:
            delim = csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
        except csv.Error:
            delim = ";" if sample.count(";") >= sample.count(",") else ","
    if delim == "\\t":
        delim = "\t"
    reader = list(csv.reader(io.StringIO(body), delimiter=delim))
    reader = [r for r in reader if any(c.strip() for c in r)]
    if not reader:
        return [], []
    if m.has_header:
        header = [h.strip() for h in reader[0]]
        return header, reader[1:]
    width = max(len(r) for r in reader)
    return [str(i) for i in range(width)], reader


def preview(content: bytes, m: CsvMapping, limit: int = 15) -> dict:
    text = decode(content, m.encoding)
    header, rows = _rows(text, m)
    return {"header": header, "rows": rows[:limit], "row_count": len(rows)}


def header_of(content: bytes, m: CsvMapping) -> list[str]:
    """The column names of a file as the mapping reads it."""
    return _rows(decode(content, m.encoding), m)[0]


def rebuild(header: list[str], rows: list[list[str]], m: CsvMapping) -> tuple[bytes, CsvMapping]:
    """A file made of the given header and raw rows (as stored), with the mapping that reads it."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return out.getvalue().encode(), m.model_copy(update={"delimiter": ";", "encoding": "utf-8", "skip_rows": 0,
                                                         "has_header": True})


def _col(header: list[str], row: list[str], name: str | None) -> str | None:
    if not name:
        return None
    try:
        idx = header.index(name)
    except ValueError:
        if name.isdigit():
            idx = int(name)
        else:
            raise CsvError(f"Column '{name}' not found") from None
    if idx >= len(row):
        return None
    v = row[idx].strip()
    return v or None


def parse_amount(v: str | None, decimal_sep: str = ".") -> Decimal | None:
    if v is None:
        return None
    s = v.strip().replace("−", "-").replace(" ", "").replace(" ", "")
    s = re.sub(r"[A-Za-z]{3}$|^[A-Za-z]{3}", "", s)  # currency code prefix / suffix
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.endswith("-"):
        neg, s = True, s[:-1]
    if decimal_sep == ",":
        s = s.replace(".", "").replace("'", "").replace(",", ".")
    else:
        s = s.replace(",", "").replace("'", "").replace("’", "")
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise CsvError(f"Invalid amount '{v}'") from e
    return -d if neg else d


def _parse_date(v: str | None, fmt: str) -> dt.date | None:
    if not v:
        return None
    v = v.strip()
    candidates = [v, v.split(" ")[0], v.split("T")[0]]
    for f in (fmt, "%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d.%m.%y"):
        for c in candidates:
            try:
                return dt.datetime.strptime(c, f).date()
            except ValueError:
                continue
    try:
        return dt.date.fromisoformat(v[:10])
    except ValueError as e:
        raise CsvError(f"Invalid date '{v}' (expected {fmt})") from e


def _column_sign(header: list[str], rows: list[list[str]], column: str | None, sep: str) -> int:
    """-1 when a debit/credit column is written with negative numbers (some banks do), else 1."""
    pos = neg = 0
    for row in rows:
        try:
            v = parse_amount(_col(header, row, column), sep)
        except CsvError:
            continue
        if v:
            pos += v > 0
            neg += v < 0
    return -1 if neg > pos else 1


def _date_or_none(v: str | None, fmt: str) -> dt.date | None:
    try:
        return _parse_date(v, fmt)
    except CsvError:
        return None


def _fallback_date_column(rows: list[list[str]], m: CsvMapping, header: list[str]) -> int | None:
    """The other column holding a date on most rows (e.g. the booking date next to the purchase date).

    Card exports leave the purchase date empty on payments and fees; those rows are dated by it."""
    try:
        primary = header.index(m.date_column) if m.date_column in header else int(m.date_column)
    except ValueError:
        primary = -1
    width = max((len(r) for r in rows), default=0)
    best, best_n = None, 0
    for i in range(width):
        if i == primary:
            continue
        n = sum(1 for r in rows if i < len(r) and _date_or_none(r[i].strip() or None, m.date_format))
        if n > best_n:
            best, best_n = i, n
    return best if best is not None and best_n * 2 >= len(rows) else None


# an undated row adding up the file's rows (Viseca: "Total des écritures de carte"): checked, not imported
TOTAL = re.compile(r"\btota(?:l|ux)\b|\bsumme\b", re.IGNORECASE)

# an undated row giving the balance before the statement's rows (Viseca: "Report de solde")
CARRIED = re.compile(r"report de solde|solde report[ée]|solde pr[ée]c[ée]dent|ancien solde|saldovortrag|saldo[ -]?übertrag|"
                     r"balance (?:brought|carried) forward|previous balance", re.IGNORECASE)


def _has_amount(header: list[str], row: list[str], m: CsvMapping) -> bool:
    cols = [m.debit_column, m.credit_column] if m.amount_mode == "debit_credit" else [m.amount_column]
    for c in cols:
        try:
            if parse_amount(_col(header, row, c), m.decimal_separator):
                return True
        except CsvError:
            pass
    return False


@dataclass
class CsvReport:
    """Every data row of the file is accounted for: rows == len(entries) + zero + ignored + len(errors)."""

    entries: list[ParsedEntry]
    errors: list[str]
    rows: int = 0
    zero: int = 0  # dated rows of amount 0
    ignored: int = 0  # rows that are not movements: neither date nor amount (totals, notes), a balance carried forward
    # seen from the holder (+ money in), before the first row and after the last: from the balance column, or
    # from a balance carried forward plus the rows
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None


def parse(content: bytes, m: CsvMapping, default_currency: str) -> tuple[list[ParsedEntry], list[str]]:
    r = parse_report(content, m, default_currency)
    return r.entries, r.errors


def parse_report(content: bytes, m: CsvMapping, default_currency: str, *, debt: bool = False) -> CsvReport:
    """``debt``: the account is a liability (a card): when the balances fit both ways, they are
    read as the bank shows a debt, a positive amount owed."""
    text = decode(content, m.encoding)
    header, rows = _rows(text, m)
    if not m.date_column:
        raise CsvError("Date column not configured")
    entries: list[ParsedEntry] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    sign_out = sign_in = 1
    if m.amount_mode == "debit_credit":
        sign_out = _column_sign(header, rows, m.debit_column, m.decimal_separator)
        sign_in = _column_sign(header, rows, m.credit_column, m.decimal_separator)
    fallback = _fallback_date_column(rows, m, header)
    report = CsvReport(entries, errors, rows=len(rows))
    chain: list[tuple[int, dt.date, Decimal, Decimal | None]] = []  # (line, date, amount, balance) of dated rows
    carried: Decimal | None = None  # a balance carried forward ("Report de solde"), seen from the holder
    totals: list[tuple[int, Decimal]] = []  # (line, net amount) of the file's totals rows
    for n, row in enumerate(rows, start=1 + m.skip_rows + (1 if m.has_header else 0)):
        try:
            date = _parse_date(_col(header, row, m.date_column), m.date_format)
            if date is None and m.value_date_column:
                date = _date_or_none(_col(header, row, m.value_date_column), m.date_format)
            if date is None and fallback is not None and fallback < len(row):
                date = _date_or_none(row[fallback].strip() or None, m.date_format)
            if date is None:
                if TOTAL.search(" ".join(row)) and _has_amount(header, row, m):
                    report.ignored += 1  # checked against the rows once they are all read
                    totals.append((n, _amount(header, row, m, sign_out, sign_in)))
                    continue
                if CARRIED.search(" ".join(row)) and _has_amount(header, row, m):
                    report.ignored += 1  # not a movement: the balance before the first row
                    carried = _amount(header, row, m, sign_out, sign_in)
                    continue
                if _has_amount(header, row, m):
                    errors.append(f"Line {n}: an amount but no date, not imported / un montant sans date, non importé")
                else:
                    report.ignored += 1  # a total, a note: neither date nor amount
                continue
            amount = _amount(header, row, m, sign_out, sign_in)
            if amount is None:
                errors.append(f"Line {n}: a date but no amount, not imported / une date sans montant, non importé")
                continue
            if m.balance_column:
                chain.append((n, date, amount, parse_amount(_col(header, row, m.balance_column), m.decimal_separator)))
            if amount == 0:
                report.zero += 1
                continue
            desc = " ".join(x for c in m.description_columns if (x := _col(header, row, c)))
            cp = _col(header, row, m.counterparty_column)
            ccy = _col(header, row, m.currency_column) or default_currency
            orig_amt = parse_amount(_col(header, row, m.orig_amount_column), m.decimal_separator)
            orig_ccy = _col(header, row, m.orig_currency_column)
            if orig_amt is not None and orig_ccy and orig_ccy != ccy:
                orig_amt = -abs(orig_amt) if amount < 0 else abs(orig_amt)
            else:
                orig_amt = orig_ccy = None
            ref = _col(header, row, m.reference_column)
            amount = amount.quantize(Decimal("0.01"))  # "3.0" and "3.00" are one amount, in the key too
            base = ref or f"{date}|{amount}|{' '.join(desc.lower().split())}"  # padding does not count
            seen[base] = seen.get(base, 0) + 1
            key = "csv:" + hashlib.sha256(f"{base}#{seen[base]}".encode()).hexdigest()[:40]
            entries.append(
                ParsedEntry(
                    booking_date=date,
                    value_date=_parse_date(_col(header, row, m.value_date_column), m.date_format),
                    amount=amount,
                    currency=ccy[:3].upper(),
                    description=desc[:2000],
                    counterparty=cp,
                    bank_ref=ref,
                    orig_amount=orig_amt,
                    orig_currency=orig_ccy,
                    dedup_key=key,
                    raw={"row": row},
                )
            )
        except CsvError as e:
            errors.append(f"Line {n}: {e}")
    moved = sum((e.amount for e in entries), Decimal(0))
    for n, total in totals:
        if total != moved:
            errors.append(f"Line {n}: the file's total ({total}) differs from its rows ({moved}): a row was not read / "
                          f"le total du fichier ({total}) diffère de ses lignes ({moved}) : une ligne n’a pas été lue")
    if m.balance_column:
        _balances(report, chain, debt)
    elif carried is not None:  # the statement's own starting point: its end follows from the rows
        report.opening_balance = carried.quantize(Decimal("0.01"))
        report.closing_balance = report.opening_balance + sum((e.amount for e in entries), Decimal(0))
    return report


def _amount(header: list[str], row: list[str], m: CsvMapping, sign_out: int, sign_in: int) -> Decimal | None:
    """The row's amount seen from the holder (+ money in), or None when the amount column is empty."""
    if m.amount_mode == "debit_credit":
        out_ = parse_amount(_col(header, row, m.debit_column), m.decimal_separator) or Decimal(0)
        in_ = parse_amount(_col(header, row, m.credit_column), m.decimal_separator) or Decimal(0)
        # a value with the column's unusual sign is a reversal (e.g. a refund written as -6.75 under debit)
        amount = in_ * sign_in - out_ * sign_out
    else:
        amount = parse_amount(_col(header, row, m.amount_column), m.decimal_separator)
        if amount is None:
            return None
    return -amount if m.invert_sign else amount


def _balances(report: CsvReport, chain: list[tuple[int, dt.date, Decimal, Decimal | None]], debt: bool) -> None:
    """Opening and closing balances from the balance column, and every place where a balance does not
    follow from the previous one plus the rows between (a row missing from the file, or not imported).

    Files list rows oldest or newest first, and show the balance as the holder sees it or as the bank
    does (a card's debt as a positive number): the reading where the balances follow best is used."""
    if not any(b is not None for *_, b in chain):
        report.errors.append("No balance in the balance column / aucun solde dans la colonne du solde")
        return
    # the order the dates suggest first: it wins a tie
    orders = [chain[::-1], chain] if chain[0][1] > chain[-1][1] else [chain, chain[::-1]]

    def breaks(rows, s):
        out, prev, moved = [], None, Decimal(0)
        for n, _, amount, bal in rows:
            moved += amount
            if bal is None:
                continue
            if prev is not None and s * bal != prev + moved:
                out.append((n, s * bal - prev - moved))
            prev, moved = s * bal, Decimal(0)
        return out

    rows, s, found = min(((o, s, breaks(o, s)) for o in orders for s in ((-1, 1) if debt else (1, -1))), key=lambda x: len(x[2]))
    for n, missing in found:
        report.errors.append(f"Line {n}: the balance does not follow, {missing} missing before this row / "
                             f"le solde ne suit pas, il manque {missing} avant cette ligne")
    i = next(k for k, r in enumerate(rows) if r[3] is not None)
    j = max(k for k, r in enumerate(rows) if r[3] is not None)
    report.opening_balance = (s * rows[i][3] - sum((r[2] for r in rows[: i + 1]), Decimal(0))).quantize(Decimal("0.01"))
    report.closing_balance = (s * rows[j][3] + sum((r[2] for r in rows[j + 1 :]), Decimal(0))).quantize(Decimal("0.01"))
