"""Integrity of the books: rules that must always hold, checked against the database.

Each check returns issues ``{"check", "severity", "message", ...ids}``:
- ``error``: the data breaks an accounting rule or contradicts a statement; a bug or a bad edit.
- ``warning``: a state a person can legitimately leave (a line unlinked by hand, a document removed from
  its entry) but that needs a look. The tests treat the ones in ``SUSPICIOUS`` as failures unless a test
  declares it expects them: produced by code on its own, they are bugs.

Used by the tests after every scenario (the books must come out clean) and on the live data.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

CHECKS: list = []
SUSPICIOUS = {"unbooked_statement_line", "imported_entry_without_statement", "receipt_entry_without_receipt"}


def check(fn):
    CHECKS.append(fn)
    return fn


def _rows(db: Session, sql: str, **params):
    return db.execute(text(sql), params).mappings().all()


@check
def unbalanced(db: Session, ledger_id: int) -> list[dict]:
    """Every entry has at least two lines and its lines sum to zero."""
    return [
        {"check": "unbalanced", "severity": "error", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} ({r['date']}) déséquilibrée : {r['n']} ligne(s), somme {r['s']} / unbalanced entry"}
        for r in _rows(db, """
            SELECT t.id, t.date, count(jl.id) n, coalesce(sum(jl.amount), 0) s
            FROM transactions t LEFT JOIN journal_lines jl ON jl.transaction_id = t.id
            WHERE t.ledger_id = :l GROUP BY t.id HAVING count(jl.id) < 2 OR coalesce(sum(jl.amount), 0) <> 0""", l=ledger_id)
    ]


@check
def statement_link_mismatch(db: Session, ledger_id: int) -> list[dict]:
    """A line linked to a statement line is on that statement's account, for the same amount."""
    return [
        {"check": "statement_link_mismatch", "severity": "error", "transaction_id": r["tid"], "bank_entry_id": r["beid"],
         "message": f"Écriture #{r['tid']} : ligne {r['la']} sur {r['lcode']} liée à la ligne de relevé {r['ba']} de {r['bcode']} ({r['d']}) / statement link mismatch"}
        for r in _rows(db, """
            SELECT jl.transaction_id tid, be.id beid, jl.amount la, be.amount ba, la_.code lcode, ba_.code bcode, be.booking_date d
            FROM journal_lines jl JOIN bank_entries be ON be.id = jl.bank_entry_id
            JOIN accounts la_ ON la_.id = jl.account_id JOIN accounts ba_ ON ba_.id = be.account_id
            WHERE be.ledger_id = :l AND (jl.account_id <> be.account_id OR jl.amount <> be.amount)""", l=ledger_id)
    ]


@check
def unbooked_statement_lines(db: Session, ledger_id: int) -> list[dict]:
    """Every statement line is booked (zero lines excepted: they move nothing)."""
    return [
        {"check": "unbooked_statement_line", "severity": "warning", "bank_entry_id": r["id"], "account_id": r["account_id"],
         "message": f"{r['code']} {r['d']} {r['amount']} «{r['descr']}» : sur le relevé mais dans aucune écriture / on the statement, in no entry"}
        for r in _rows(db, """
            SELECT be.id, be.account_id, a.code, be.booking_date d, be.amount, left(be.description, 60) descr
            FROM bank_entries be JOIN accounts a ON a.id = be.account_id
            LEFT JOIN journal_lines jl ON jl.bank_entry_id = be.id
            WHERE be.ledger_id = :l AND jl.id IS NULL AND be.amount <> 0""", l=ledger_id)
    ]


@check
def statement_does_not_add_up(db: Session, ledger_id: int) -> list[dict]:
    """A statement file with balances: opening + the lines of its period = closing. Otherwise lines were lost
    or misread. The lines of the period on the account, whichever file brought them: a line already known
    from another export is not stored twice. Balances are in the account's natural sign (a card's: what is
    owed), lines as the holder sees them."""
    return [
        {"check": "statement_does_not_add_up", "severity": "error", "batch_id": r["id"], "account_id": r["account_id"],
         "message": f"{r['code']} fichier «{r['filename']}» {r['from_date']}–{r['to_date']} : solde initial {r['opening_balance']} "
                    f"+ lignes {r['s']} ≠ solde final {r['closing_balance']} (écart {r['closing_balance'] - r['opening_balance'] - r['s']}) "
                    "/ statement file does not add up"}
        for r in _rows(db, """
            SELECT b.id, b.account_id, a.code, b.filename, b.from_date, b.to_date, b.opening_balance, b.closing_balance,
                   (CASE WHEN a.type IN ('asset', 'expense') THEN 1 ELSE -1 END)
                   * coalesce((SELECT sum(amount) FROM bank_entries be WHERE be.account_id = b.account_id
                                 AND be.booking_date BETWEEN b.from_date AND b.to_date), 0) s
            FROM import_batches b JOIN accounts a ON a.id = b.account_id
            WHERE b.ledger_id = :l AND b.opening_balance IS NOT NULL AND b.closing_balance IS NOT NULL""", l=ledger_id)
        if r["opening_balance"] + r["s"] != r["closing_balance"]
    ]


@check
def duplicate_statement_lines(db: Session, ledger_id: int) -> list[dict]:
    """The same line (date, amount, text) imported from two different files of one account."""
    return [
        {"check": "duplicate_statement_line", "severity": "warning", "account_id": r["account_id"],
         "message": f"{r['code']} {r['d']} {r['amount']} «{r['descr']}» : dans {r['files']} fichiers différents ({r['n']} fois) / in several files"}
        for r in _rows(db, """
            SELECT be.account_id, a.code, be.booking_date d, be.amount, left(be.description, 60) descr,
                   count(*) n, count(DISTINCT be.batch_id) files
            FROM bank_entries be JOIN accounts a ON a.id = be.account_id
            WHERE be.ledger_id = :l
            GROUP BY be.account_id, a.code, be.booking_date, be.amount, be.description
            HAVING count(DISTINCT be.batch_id) > 1""", l=ledger_id)
    ]


@check
def imported_entry_without_statement(db: Session, ledger_id: int) -> list[dict]:
    """An entry created by an import keeps at least one statement line (else it lost its reason to exist)."""
    return [
        {"check": "imported_entry_without_statement", "severity": "warning", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} {r['date']} «{r['description'][:60]}» : créée par un import, plus aucune ligne de relevé / imported entry without its statement line"}
        for r in _rows(db, """
            SELECT t.id, t.date, t.description FROM transactions t
            WHERE t.ledger_id = :l AND t.source IN ('bank', 'import', 'csv', 'camt053')
              AND NOT EXISTS (SELECT 1 FROM journal_lines jl WHERE jl.transaction_id = t.id AND jl.bank_entry_id IS NOT NULL)""",
            l=ledger_id)
    ]


@check
def receipt_entry_without_receipt(db: Session, ledger_id: int) -> list[dict]:
    """An entry created from a receipt still has a document."""
    return [
        {"check": "receipt_entry_without_receipt", "severity": "warning", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} {r['date']} «{r['description'][:60]}» : créée depuis un justificatif qui n'existe plus / its receipt was deleted"}
        for r in _rows(db, """
            SELECT t.id, t.date, t.description FROM transactions t
            WHERE t.ledger_id = :l AND t.source = 'receipt'
              AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.transaction_id = t.id)
              AND NOT EXISTS (SELECT 1 FROM journal_lines jl WHERE jl.transaction_id = t.id AND jl.bank_entry_id IS NOT NULL)""",
            l=ledger_id)
    ]


@check
def receipt_status(db: Session, ledger_id: int) -> list[dict]:
    """A receipt marked matched points to an entry or an invoice; one pointing to an entry is marked matched."""
    return [
        {"check": "receipt_status", "severity": "error", "receipt_id": r["id"],
         "message": f"Justificatif #{r['id']} «{r['filename'][:50]}» : statut «{r['status']}» mais "
                    + ("lié à l'écriture #%s" % r["transaction_id"] if r["transaction_id"] else "lié à rien") + " / receipt status mismatch"}
        for r in _rows(db, """
            SELECT id, filename, status, transaction_id FROM receipts
            WHERE ledger_id = :l AND ((status = 'matched' AND transaction_id IS NULL AND invoice_id IS NULL)
                                   OR (status <> 'matched' AND transaction_id IS NOT NULL))""", l=ledger_id)
    ]


@check
def receipt_amount_differs(db: Session, ledger_id: int) -> list[dict]:
    """The total read on a receipt matches the entry it is attached to (within 5 cents)."""
    out = []
    for r in _rows(db, """
            SELECT r.id, r.filename, r.transaction_id, r.extracted, l.base_currency,
                   (SELECT sum(amount) FROM journal_lines WHERE transaction_id = r.transaction_id AND amount > 0) tot
            FROM receipts r JOIN ledgers l ON l.id = r.ledger_id
            WHERE r.ledger_id = :l AND r.transaction_id IS NOT NULL AND r.kind = 'receipt'""", l=ledger_id):
        ex = r["extracted"] or {}
        try:
            total = Decimal(str(ex.get("total")))
        except Exception:  # noqa: BLE001 - nothing read
            continue
        if (ex.get("currency") or r["base_currency"]) != r["base_currency"] or r["tot"] is None:
            continue
        if abs(abs(total) - r["tot"]) > Decimal("0.05"):
            out.append({"check": "receipt_amount_differs", "severity": "warning", "receipt_id": r["id"],
                        "transaction_id": r["transaction_id"],
                        "message": f"Justificatif #{r['id']} «{r['filename'][:40]}» : {total}, écriture #{r['transaction_id']} : {r['tot']} / amounts differ"})
    return out


@check
def confirmed_on_suspense(db: Session, ledger_id: int) -> list[dict]:
    """A confirmed entry is fully classified: nothing left on the suspense account."""
    return [
        {"check": "confirmed_on_suspense", "severity": "error", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} {r['date']} «{r['description'][:60]}» : confirmée mais {r['amount']} encore à classer / confirmed but unclassified"}
        for r in _rows(db, """
            SELECT t.id, t.date, t.description, jl.amount FROM transactions t
            JOIN journal_lines jl ON jl.transaction_id = t.id JOIN accounts a ON a.id = jl.account_id
            WHERE t.ledger_id = :l AND a.kind = 'suspense' AND t.state = 'confirmed'""", l=ledger_id)
    ]


@check
def lines_on_group_accounts(db: Session, ledger_id: int) -> list[dict]:
    """Group (heading) accounts hold no lines."""
    return [
        {"check": "line_on_group_account", "severity": "error", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} : ligne sur le compte de regroupement {r['code']} / line on a group account"}
        for r in _rows(db, """
            SELECT DISTINCT t.id, a.code FROM transactions t JOIN journal_lines jl ON jl.transaction_id = t.id
            JOIN accounts a ON a.id = jl.account_id WHERE t.ledger_id = :l AND a.is_group""", l=ledger_id)
    ]


@check
def opening_balance(db: Session, ledger_id: int) -> list[dict]:
    """The opening entry of an account matches its opening balance and date; at most one per account."""
    out = []
    for r in _rows(db, """
            SELECT a.id, a.code, a.type, a.opening_balance ob, a.opening_date od,
                   count(jl.id) n, coalesce(sum(jl.amount), 0) s, min(t.date) d
            FROM accounts a
            LEFT JOIN journal_lines jl ON jl.account_id = a.id
                 AND jl.transaction_id IN (SELECT id FROM transactions WHERE source = 'opening')
            LEFT JOIN transactions t ON t.id = jl.transaction_id
            WHERE a.ledger_id = :l AND a.kind <> 'equity' GROUP BY a.id""", l=ledger_id):
        # the opening balance is in the account's natural sign (a card's debt is positive)
        ob = (r["ob"] or Decimal(0)) * (1 if r["type"] in ("asset", "expense") else -1)
        if r["n"] > 1 or r["s"] != ob or (r["n"] and r["d"] != r["od"]):
            out.append({"check": "opening_balance", "severity": "error", "account_id": r["id"],
                        "message": f"{r['code']} : solde initial {ob} au {r['od']}, mais {r['n']} écriture(s) d'ouverture de {r['s']} au {r['d']} / opening balance mismatch"})
    return out


@check
def before_statements(db: Session, ledger_id: int) -> list[dict]:
    """On an account with statements, nothing is booked before its opening date (by statement date when linked)."""
    return [
        {"check": "before_opening", "severity": "warning", "transaction_id": r["id"],
         "message": f"Écriture #{r['id']} du {r['date']} sur {r['code']} : au plus tard le jour du solde initial ({r['opening_date']}), "
                    "qui est le solde en fin de journée : comptée deux fois ? / on or before the opening balance date"}
        for r in _rows(db, """
            SELECT t.id, coalesce(be.booking_date, t.date) date, a.code, a.opening_date FROM transactions t
            JOIN journal_lines jl ON jl.transaction_id = t.id JOIN accounts a ON a.id = jl.account_id
            LEFT JOIN bank_entries be ON be.id = jl.bank_entry_id
            WHERE t.ledger_id = :l AND t.source <> 'opening' AND a.opening_date IS NOT NULL
              AND coalesce(be.booking_date, t.date) <= a.opening_date
              AND EXISTS (SELECT 1 FROM import_batches b WHERE b.account_id = a.id)""", l=ledger_id)
    ]


@check
def invoice_links(db: Session, ledger_id: int) -> list[dict]:
    """A paid invoice has its payment entry; an invoice with a booking is not a draft."""
    return [
        {"check": "invoice_link", "severity": "error", "invoice_id": r["id"],
         "message": f"Facture #{r['id']} «{(r['issuer'] or '')[:40]}» : statut «{r['status']}» "
                    + ("sans écriture" if r["transaction_id"] is None else f"mais comptabilisée en #{r['transaction_id']}")
                    + " / invoice status mismatch"}
        for r in _rows(db, """
            SELECT id, issuer, status, transaction_id FROM invoices
            WHERE ledger_id = :l AND ((status = 'paid' AND transaction_id IS NULL AND NOT EXISTS
                       (SELECT 1 FROM journal_lines jl WHERE jl.invoice_id = invoices.id))
                   OR (status = 'draft' AND transaction_id IS NOT NULL))""", l=ledger_id)
    ]


@check
def invoice_sent_lines(db: Session, ledger_id: int) -> list[dict]:
    """An invoice sent is booked and settled on its client's account only."""
    return [
        {"check": "invoice_sent_line", "severity": "error", "invoice_id": r["id"], "transaction_id": r["tid"],
         "message": f"Facture n° {r['number']} : écriture #{r['tid']} sur {r['code']} au lieu du compte du client "
                    "/ invoice sent booked outside the client's account"}
        for r in _rows(db, """
            SELECT i.id, i.number, jl.transaction_id tid, a.code
            FROM invoices i JOIN journal_lines jl ON jl.invoice_id = i.id JOIN accounts a ON a.id = jl.account_id
            WHERE i.ledger_id = :l AND i.direction = 'out' AND jl.account_id <> i.party_account_id""", l=ledger_id)
    ]


def run(db: Session, ledger_id: int) -> list[dict]:
    issues: list[dict] = []
    for fn in CHECKS:
        issues += fn(db, ledger_id)
    return issues
