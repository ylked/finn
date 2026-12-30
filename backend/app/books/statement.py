"""Statement lines: import, book, link, unlink, merge transfer halves, delete an import.

Rules (docs/ARCHITECTURE.md): every statement line is booked — in its own entry or linked to an
existing line of the same account and amount; removing a link gives the line its own entry again;
statement-backed lines keep their account and amount; imported files are kept and every row of them
is accounted for.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..accounting import (
    AccountingError,
    LineIn,
    create_transaction,
    get_setting,
    set_opening_balance,
    suspense_account,
)
from ..config import get_settings
from ..history import mark
from ..importers.camt053 import ParsedEntry, ParsedStatement
from ..matching import find_line_match
from ..models import (
    Account,
    BankEntry,
    ImportBatch,
    Invoice,
    JournalLine,
    Ledger,
    Transaction,
)
from . import entries
from .errors import Conflict, NotFound

if TYPE_CHECKING:
    from ..importers.csv_import import CsvMapping

log = logging.getLogger(__name__)


class DuplicateFile(ValueError):
    pass


@dataclass
class ImportResult:
    batch_id: int | None
    account_id: int
    filename: str
    total: int = 0
    new: int = 0
    duplicates: int = 0
    zero: int = 0  # 0.00 lines (e.g. month-end closing entry without fees): no effect, not booked
    matched: int = 0
    classified_by_rule: int = 0
    errors: list[str] = field(default_factory=list)
    opening_set: bool = False


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ----------------------------------------------------------------------------- files
def keep_file(ledger_id: int, name: str, content: bytes) -> Path | None:
    """Keep every uploaded statement file as received (a row an importer skipped can then be
    recovered from it). Stored by content hash, so a file is kept once."""
    d = Path(get_settings().upload_dir) / str(ledger_id) / "imports"
    p = d / (sha256(content) + (Path(name).suffix.lower()[:10] or ".bin"))
    try:
        d.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_bytes(content)
        return p
    except OSError:
        log.exception("could not keep the imported file %s", name)
        return None


def kept_file(ledger_id: int, file_hash: str) -> Path | None:
    d = Path(get_settings().upload_dir) / str(ledger_id) / "imports"
    return next(iter(sorted(d.glob(file_hash.split(":")[0] + ".*"))), None) if d.is_dir() else None


def reread(db: Session, ledger: Ledger, batch: ImportBatch, m: CsvMapping) -> int:
    """Read the lines of a CSV import again with a corrected mapping (a wrong date column...). Only
    what a mapping decides without changing the books may change: the booking and value dates and
    the duplicate key. Every line must keep its amount and text, else nothing changes. The rows come
    from what each line keeps (its raw row), under the header of the file, or for a file imported
    before files were kept, of another file of the account with as many columns. Entries are
    re-dated after (``redate``). Returns the number of lines whose dates changed."""
    from ..importers import csv_import

    if batch.ledger_id != ledger.id:
        raise NotFound("Import not found")
    if batch.kind != "csv":
        raise AccountingError("Only CSV imports are read with a mapping")
    lines = list(db.scalars(select(BankEntry).where(BankEntry.batch_id == batch.id).order_by(BankEntry.id)))
    if not lines:  # all its rows were known from other files: only its period is read again
        own = kept_file(ledger.id, batch.file_sha256)
        if own is not None:
            dates = [e.booking_date for e in csv_import.parse_report(
                own.read_bytes(), m, batch.account.currency, debt=batch.account.type == "liability").entries]
            if dates:
                batch.from_date, batch.to_date = min(dates), max(dates)
        return 0
    rows = [list(be.raw["row"]) for be in lines]
    width = max(len(r) for r in rows)
    header = None
    for b in [batch, *db.scalars(select(ImportBatch).where(ImportBatch.account_id == batch.account_id,
                                                             ImportBatch.kind == "csv", ImportBatch.id != batch.id))]:
        p = kept_file(ledger.id, b.file_sha256)
        if p is not None:
            h = csv_import.header_of(p.read_bytes(), m)
            if len(h) == width:
                header = h
                break
    if header is None:
        raise AccountingError("No kept file of this account has the columns of these lines")
    content, mm = csv_import.rebuild(header, rows, m)
    rep = csv_import.parse_report(content, mm, batch.account.currency, debt=batch.account.type == "liability")
    if rep.errors or len(rep.entries) != len(lines):
        raise AccountingError("This mapping does not read these lines: " + "; ".join(rep.errors[:3]))
    for be, e in zip(lines, rep.entries):
        if e.amount != be.amount or e.description != be.description:
            raise AccountingError(f"This mapping changes a line ({be.booking_date} {be.amount} {be.description[:40]}): "
                                  "only dates may change")
    taken = set(db.scalars(select(BankEntry.dedup_key).where(BankEntry.account_id == batch.account_id,
                                                             BankEntry.batch_id != batch.id)))
    if any(e.dedup_key in taken for e in rep.entries):
        raise AccountingError("Read this way, a line would be the same as one of another import")
    changed = sum(1 for be, e in zip(lines, rep.entries) if (be.booking_date, be.value_date) != (e.booking_date, e.value_date))
    # the database lets the dates of imported lines change only in a declared re-read (migration 0016)
    db.execute(text("SET LOCAL finn.reread = 'on'"))
    for be in lines:  # free the keys first: a line may take the key another one had
        be.dedup_key = f"reread:{be.id}"
    db.flush()
    for be, e in zip(lines, rep.entries):
        be.booking_date, be.value_date, be.dedup_key = e.booking_date, e.value_date, e.dedup_key
    # the file's period: all its rows (those already known from other files are not stored in this import)
    own = kept_file(ledger.id, batch.file_sha256)
    rows_all = rep.entries
    if own is not None:
        rows_all = csv_import.parse_report(own.read_bytes(), m, batch.account.currency,
                                           debt=batch.account.type == "liability").entries or rows_all
    batch.from_date = min(e.booking_date for e in rows_all)
    batch.to_date = max(e.booking_date for e in rows_all)
    db.flush()
    redate(db, ledger)
    return changed


# ----------------------------------------------------------------------------- dates
REDATE_SQL = """
SELECT t.id, sub.d
FROM transactions t JOIN (
    SELECT jl.transaction_id,
           min(CASE WHEN :use_value THEN coalesce(be.value_date, be.booking_date) ELSE be.booking_date END) AS d
    FROM journal_lines jl JOIN bank_entries be ON be.id = jl.bank_entry_id
    WHERE jl.ledger_id = :ledger_id
    GROUP BY jl.transaction_id
) sub ON t.id = sub.transaction_id
WHERE t.ledger_id = :ledger_id AND t.source IN ('bank', 'csv') AND t.date <> sub.d
"""


def entry_date(ledger: Ledger, be: BankEntry) -> dt.date:
    """Date given to an entry created from a statement line (ledger setting ``bank_date``)."""
    if get_setting(ledger, "bank_date", "value") == "value" and be.value_date:
        return be.value_date
    return be.booking_date


def redate(db: Session, ledger: Ledger) -> int:
    """Re-date entries created from statement lines after the ``bank_date`` setting changed.
    Manual entries that were only matched to a statement line keep their own date. Done entry by
    entry, so the history records it and closed periods are respected."""
    use_value = get_setting(ledger, "bank_date", "value") == "value"
    wanted = dict(db.execute(text(REDATE_SQL), {"use_value": use_value, "ledger_id": ledger.id}).all())
    for tx in db.scalars(select(Transaction).where(Transaction.id.in_(wanted or {0}))):
        tx.date = wanted[tx.id]
    db.flush()
    return len(wanted)


# ----------------------------------------------------------------------------- booking and links
def _attach(ln: JournalLine, be: BankEntry) -> None:
    if ln.account_id != be.account_id or ln.amount != be.amount:
        raise AccountingError("Line must be on the same account and for the same amount as the statement line")
    ln.bank_entry_id = be.id
    if be.orig_amount is not None and ln.orig_amount is None:
        ln.orig_amount, ln.orig_currency = be.orig_amount, be.orig_currency


def holder(db: Session, be: BankEntry) -> JournalLine | None:
    """The journal line a statement line backs, read from the database (the ``be.line`` relationship
    may be stale within a session that just changed links)."""
    db.flush()
    return db.scalar(select(JournalLine).where(JournalLine.bank_entry_id == be.id))


def standalone(tx: Transaction) -> bool:
    """An entry created from a single statement line (a link can absorb it)."""
    return tx.source in ("bank", "csv") and sum(1 for x in tx.lines if x.bank_entry_id) == 1


def book_line(db: Session, ledger: Ledger, be: BankEntry, user_id: int | None, *, allow_match: bool = True,
              matcher=None) -> tuple[str, Transaction]:
    """Book a statement line: link it to an existing unreconciled line (same account and amount, close
    in date) or give it its own entry to classify. Returns (how, entry)."""
    from ..merchants import Matcher
    from . import feeds

    if holder(db, be) is not None:
        raise Conflict("Statement line already booked")
    account = db.get(Account, be.account_id)
    if allow_match:
        line = feeds.provisional_line(db, be)
        if line is not None:
            return "matched", _back(db, ledger, be, line, matcher)
    if allow_match and get_setting(ledger, "auto_match", True):
        tol = int(get_setting(ledger, "match_tolerance_days", 7))
        line = find_line_match(db, ledger.id, account.id, be.amount, entry_date(ledger, be),
                               f"{be.counterparty or ''} {be.description}", tol)
        if line is not None:
            return "matched", _back(db, ledger, be, line, matcher)

    suspense = suspense_account(db, ledger.id)
    tx = create_transaction(
        db, ledger.id, entry_date(ledger, be), be.description[:500] or (be.counterparty or ""),
        [LineIn(account.id, be.amount, None, be.orig_amount, be.orig_currency, be.id), LineIn(suspense.id, -be.amount)],
        source="bank" if be.batch.kind == "camt053" else "csv", state="unclassified", counterparty=be.counterparty,
        user_id=user_id,
    )
    mark(db, tx, "import", f"Import {be.batch.filename}")
    matcher = matcher or Matcher(db, ledger)
    if allow_match and get_setting(ledger, "auto_match", True):
        from .invoices import link_payment, match_entry

        inv = match_entry(db, ledger, tx, holder(db, be), be)
        if inv is not None:
            db.refresh(tx, ["lines"])
            link_payment(db, ledger, inv, tx)
            tx.ai_status = "done"
            return "invoice", tx
    from ..ai.classify import apply_rules

    if apply_rules(db, tx):
        tx.ai_status = "done"
        matcher.detect(tx)
        return "rule", tx
    tx.ai_status = "pending" if get_setting(ledger, "auto_classify", True) else "none"
    # when the AI will look at it, let it name unknown merchants instead of guessing from the text now
    matcher.detect(tx, guess=not (tx.ai_status == "pending" and get_settings().ai_enabled))
    return "new", tx


def _back(db: Session, ledger: Ledger, be: BankEntry, line: JournalLine, matcher) -> Transaction:
    """Import: the statement line backs an existing line, and takes over an entry a feed made."""
    from ..merchants import Matcher
    from . import feeds

    tx = line.transaction
    mark(db, tx, "import", f"Rapprochée à l'import / reconciled on import ({be.batch.filename})")
    _attach(line, be)
    if tx.source == "feed":
        feeds.take_over(db, ledger, tx, be)
    if tx.merchant_id is None:
        (matcher or Matcher(db, ledger)).detect(tx, guess=False)
    return tx


def link(db: Session, ledger: Ledger, be: BankEntry, ln: JournalLine) -> Transaction:
    """Reconcile a statement line with an existing unreconciled line by hand. When the statement line
    has its own entry (imported separately), that duplicate is absorbed into ``ln``'s entry."""
    if be.ledger_id != ledger.id or ln.ledger_id != ledger.id:
        raise NotFound("Not found")
    if ln.bank_entry_id or ln.account_id != be.account_id or ln.amount != be.amount:
        raise AccountingError("Line must be on the same account, same amount, and not reconciled yet")
    tx = ln.transaction
    if tx.source == "opening":
        raise Conflict("An opening balance is not a statement movement")
    current = holder(db, be)
    old = current.transaction if current is not None else None
    if old is not None:
        if old.id == tx.id or not standalone(old):
            raise Conflict("Entry is already reconciled with another transaction")
        if any(x.invoice_id for x in old.lines) or db.scalar(select(Invoice.id).where(Invoice.transaction_id == old.id)):
            raise Conflict("The statement line's entry is linked to an invoice; unlink it first")
        current.bank_entry_id = None
        db.flush()
    _attach(ln, be)
    db.flush()
    if old is not None:
        entries.absorb(db, old, tx, why="rapprochement manuel / manual match")
    return tx


def unlink(db: Session, ledger: Ledger, be: BankEntry) -> Transaction:
    """Detach a statement line from the entry it was matched to; it gets its own entry (to classify)."""
    current = holder(db, be) if be.ledger_id == ledger.id else None
    if current is None:
        raise NotFound("Statement line not matched")
    tx = current.transaction
    if standalone(tx):
        raise Conflict("Cette écriture a été créée depuis cette ligne : rien à délier / created from this line")
    mark(db, tx, None, "Ligne de relevé déliée / statement line unlinked")
    current.bank_entry_id = None
    db.flush()
    _, new_tx = book_line(db, ledger, be, db.info.get("user_id"), allow_match=False)
    return new_tx


def merge_transfer(db: Session, tx: Transaction) -> list[int]:
    """Merge the two halves of a transfer between two accounts that both have statements.

    Example: a card charge classified as a top-up of a prepaid card whose own statement is imported
    too. The card statement gave "card -20 / prepaid +20" and the prepaid statement "prepaid +20 /
    suspense -20": the same money counted twice. The other statement line moves onto ``tx`` and its
    entry is absorbed.

    Only a clear mirror is merged: same account and signed amount, close in date, the other entry
    created from that single statement line with its other side on suspense, on one of ``tx``'s own
    accounts or not reviewed yet, and no invoice. Returns the ids of absorbed entries."""
    if tx.source == "opening":
        return []
    ledger = db.get(Ledger, tx.ledger_id)
    tol = int(get_setting(ledger, "match_tolerance_days", 7))
    removed: list[int] = []
    for ln in list(tx.lines):
        if ln.bank_entry_id is not None:
            continue
        others = {x.account_id for x in tx.lines if x is not ln}
        cands = db.scalars(
            select(JournalLine).join(Transaction)
            .where(JournalLine.ledger_id == tx.ledger_id, JournalLine.account_id == ln.account_id,
                   JournalLine.amount == ln.amount, JournalLine.bank_entry_id.is_not(None), Transaction.id != tx.id,
                   Transaction.source.in_(("bank", "csv")),
                   Transaction.date.between(tx.date - dt.timedelta(days=tol), tx.date + dt.timedelta(days=tol)))
            .with_for_update(of=Transaction, skip_locked=True)
        ).all()

        def mirror(c: JournalLine) -> bool:
            d = c.transaction
            return (
                all(x is c or (x.bank_entry_id is None and (x.account.kind == "suspense" or x.account_id in others
                                                            or d.state != "confirmed"))
                    for x in d.lines)
                and not any(x.invoice_id for x in d.lines)
                and db.scalar(select(Invoice.id).where(Invoice.transaction_id == d.id).limit(1)) is None
            )

        cands = sorted((c for c in cands if mirror(c)), key=lambda c: abs((c.transaction.date - tx.date).days))
        if not cands or (len(cands) > 1 and cands[0].transaction.date == cands[1].transaction.date):
            continue  # nothing, or ambiguous
        c = cands[0]
        d = c.transaction
        be = c.bank_entry
        c.bank_entry_id = None
        db.flush()
        _attach(ln, be)
        db.flush()
        removed.append(d.id)
        entries.absorb(db, d, tx, actor="merge")
    return removed


# ----------------------------------------------------------------------------- import
def import_statement(db: Session, ledger: Ledger, account: Account, *, kind: str, filename: str, file_hash: str,
                     rows: list[ParsedEntry], statement: ParsedStatement | None = None,
                     balances: tuple[Decimal | None, Decimal | None] | None = None,
                     user_id: int | None = None) -> ImportResult:
    """Store the rows of a parsed file as statement lines and book them. The same file again only adds
    the rows an earlier import missed (e.g. after an importer fix).

    ``balances``: (opening, closing) of a file without statement (a CSV with a balance column), seen
    from the holder like the rows (+ money in)."""
    if statement is not None:
        balances = (statement.opening_balance, statement.closing_balance)
    natural = 1 if account.type in ("asset", "expense") else -1  # a card's balance is what is owed
    opening, closing = ((natural * v if v is not None else None) for v in (balances or (None, None)))
    prior = db.scalar(select(ImportBatch).where(ImportBatch.ledger_id == ledger.id, ImportBatch.file_sha256 == file_hash))
    if prior is not None:
        if statement is not None or prior.account_id != account.id:
            raise DuplicateFile(filename)
        filled = closing is not None and prior.closing_balance is None
        if filled:  # the same file read again with its balance column
            prior.opening_balance, prior.closing_balance = opening, closing
        known = Counter(json.dumps(r, sort_keys=True) for r in db.scalars(select(BankEntry.raw).where(BankEntry.batch_id == prior.id)))
        missing, dup, zero = [], 0, 0
        for e in rows:
            k = json.dumps(e.raw, sort_keys=True)
            if known[k]:
                known[k] -= 1
                dup += 1
            elif e.amount:
                missing.append(e)
            else:
                zero += 1
        if not missing and not filled:
            raise DuplicateFile(filename)
        res = ImportResult(prior.id, account.id, filename, total=len(rows), duplicates=dup, zero=zero)
        return _add_rows(db, ledger, account, prior, missing, filename, user_id, res=res, added=True)
    batch = ImportBatch(
        ledger_id=ledger.id, account_id=account.id, kind=kind, filename=filename[:500], file_sha256=file_hash,
        statement_id=statement.statement_id if statement else None,
        from_date=statement.from_date if statement else min((e.booking_date for e in rows), default=None),
        to_date=statement.to_date if statement else max((e.booking_date for e in rows), default=None),
        opening_balance=opening, closing_balance=closing, created_by=user_id,
    )
    db.add(batch)
    db.flush()
    res = ImportResult(batch.id, account.id, filename, total=len(rows))
    # the account holder's name(s): money from/to them is an own-account transfer
    if statement and statement.owner:
        names = list((ledger.settings or {}).get("owner_names", []))
        if statement.owner not in names:
            ledger.settings = {**(ledger.settings or {}), "owner_names": [*names, statement.owner]}
    # opening balance from the earliest camt statement, unless configured earlier
    if statement and statement.opening_balance is not None and statement.from_date:
        opening_date = statement.from_date - dt.timedelta(days=1)
        has_earlier = db.scalar(select(func.count(BankEntry.id)).where(
            BankEntry.account_id == account.id, BankEntry.booking_date < statement.from_date))
        if not has_earlier and (account.opening_date is None or opening_date < account.opening_date):
            set_opening_balance(db, account, statement.opening_balance, opening_date, user_id)
            res.opening_set = True
    return _add_rows(db, ledger, account, batch, rows, filename, user_id, res=res)


def _add_rows(db: Session, ledger: Ledger, account: Account, batch: ImportBatch, rows: list[ParsedEntry],
              filename: str, user_id: int | None, res: ImportResult | None = None, added: bool = False) -> ImportResult:
    from ..ai.receipts import rematch_unmatched
    from ..merchants import Matcher

    res = res or ImportResult(batch.id, account.id, filename, total=len(rows))
    existing = set(db.scalars(select(BankEntry.dedup_key).where(
        BankEntry.account_id == account.id, BankEntry.dedup_key.in_([e.dedup_key for e in rows]))))
    # CSV rows also count as known when the very same row is already stored on the account: the key
    # depends on the column mapping, so a re-export read with other settings would duplicate everything.
    # Counted, so two identical rows in a file stay two lines.
    raw_known: Counter[str] = Counter()
    if batch.kind == "csv":
        raw_known.update(json.dumps(r, sort_keys=True) for r in db.scalars(
            select(BankEntry.raw).where(BankEntry.account_id == account.id, BankEntry.batch_id != batch.id)))
    matcher = Matcher(db, ledger)
    for e in rows:
        if e.amount == 0:
            res.zero += 1
            continue
        rk = json.dumps(e.raw, sort_keys=True) if raw_known else None
        if rk and raw_known[rk]:
            raw_known[rk] -= 1
            res.duplicates += 1
            continue
        if e.dedup_key in existing:
            res.duplicates += 1
            continue
        existing.add(e.dedup_key)
        be = BankEntry(
            ledger_id=ledger.id, account_id=account.id, batch_id=batch.id, booking_date=e.booking_date,
            value_date=e.value_date, amount=e.amount, currency=e.currency or account.currency,
            orig_amount=e.orig_amount, orig_currency=e.orig_currency, exchange_rate=e.exchange_rate,
            description=e.description, counterparty=e.counterparty, counterparty_iban=e.counterparty_iban,
            remittance_info=e.remittance_info, bank_ref=e.bank_ref, end_to_end_id=e.end_to_end_id, tx_code=e.tx_code,
            raw=e.raw, dedup_key=e.dedup_key,
        )
        be.batch = batch
        db.add(be)
        db.flush()
        how, _ = book_line(db, ledger, be, user_id, matcher=matcher)
        res.new += 1
        if how == "matched":
            res.matched += 1
        elif how in ("rule", "invoice"):
            res.classified_by_rule += 1
    if added:
        batch.entries_total = (batch.entries_total or 0) + len(rows)
        batch.entries_new = (batch.entries_new or 0) + res.new
        batch.entries_matched = (batch.entries_matched or 0) + res.matched
        dates = [e.booking_date for e in rows]
        batch.from_date = min(d for d in (batch.from_date, *dates) if d)
        batch.to_date = max(d for d in (batch.to_date, *dates) if d)
    else:
        batch.entries_total, batch.entries_new, batch.entries_matched = res.total, res.new, res.matched
    db.flush()
    rematch_unmatched(db, ledger.id)
    return res


def delete_import(db: Session, ledger: Ledger, batch: ImportBatch) -> dict:
    """Remove an imported file: entries created from its lines are deleted, entries that were only
    matched to them keep existing (unlinked)."""
    if batch.ledger_id != ledger.id:
        raise NotFound("Import not found")
    entry_ids = set(db.scalars(select(BankEntry.id).where(BankEntry.batch_id == batch.id)))
    lines = db.scalars(select(JournalLine).where(JournalLine.bank_entry_id.in_(entry_ids or {0}))).all()
    doomed: dict[int, Transaction] = {}
    unlinked = 0
    for ln in lines:
        tx = ln.transaction
        others = [x for x in tx.lines if x.bank_entry_id and x.bank_entry_id not in entry_ids]
        if tx.source in ("bank", "csv") and not others:
            doomed[tx.id] = tx
        else:
            mark(db, tx, None, f"Relevé supprimé / statement deleted: {batch.filename}")
            unlinked += 1
        ln.bank_entry_id = None
    db.flush()
    for tx in doomed.values():
        db.refresh(tx, ["lines"])
        entries.delete(db, tx, note=f"Relevé supprimé / statement deleted: {batch.filename}")
    db.delete(batch)
    db.flush()
    # an opening balance from a now-missing statement stays; the user can edit it on the account
    return {"deleted_transactions": len(doomed), "unlinked": unlinked}
