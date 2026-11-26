"""The integrity checks themselves, and a full life cycle that must keep the books consistent at every step."""

import json

from sqlalchemy import text

from app import integrity
from app.db import SessionLocal

from .test_accounting import camt_files


def _issues(strict: bool = True) -> list[str]:
    with SessionLocal() as db:
        lids = [x for (x,) in db.execute(text("SELECT id FROM ledgers"))]
        return [f"{i['check']}: {i['message']}" for lid in lids for i in integrity.run(db, lid)
                if i["severity"] == "error" or (strict and i["check"] in integrity.SUSPICIOUS)]


def _checks_on_corrupted(sql: str, **params) -> set[str]:
    """Break the data inside a transaction, run the checks, roll back."""
    with SessionLocal() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))  # past the database's own guards
        for part in sql.split("; "):
            db.execute(text(part), {k: v for k, v in params.items() if f":{k}" in part})
        lid = db.execute(text("SELECT id FROM ledgers LIMIT 1")).scalar()
        found = {i["check"] for i in integrity.run(db, lid)}
        db.rollback()
    return found


def _import(client, accounts):
    bank = accounts["1020"]["id"]
    client.patch(f"/api/accounts/{bank}", json={"iban": "CH690027427423101840J"})
    r = client.post("/api/imports", files=camt_files()).json()
    assert all(x["status"] == "ok" for x in r["results"]), r
    return bank


def _imported(client, bank):
    items = client.get("/api/transactions", params={"source": "imported", "account_id": bank, "limit": 500}).json()["items"]
    return sorted(items, key=lambda t: (t["date"], t["id"]))


def test_each_check_catches_its_problem(client, accounts):
    _import(client, accounts)
    assert _issues() == []
    with SessionLocal() as db:
        line = db.execute(text("SELECT id, transaction_id, bank_entry_id FROM journal_lines WHERE bank_entry_id IS NOT NULL LIMIT 1")).one()
        batch = db.execute(text("SELECT id FROM import_batches WHERE closing_balance IS NOT NULL LIMIT 1")).scalar()
    assert "unbalanced" in _checks_on_corrupted("UPDATE journal_lines SET amount = amount + 1 WHERE id = :i", i=line.id)
    assert "statement_link_mismatch" in _checks_on_corrupted("UPDATE bank_entries SET amount = amount - 1 WHERE id = :i", i=line.bank_entry_id)
    found = _checks_on_corrupted("UPDATE journal_lines SET bank_entry_id = NULL WHERE id = :i", i=line.id)
    assert {"unbooked_statement_line", "imported_entry_without_statement"} <= found
    assert "statement_does_not_add_up" in _checks_on_corrupted("UPDATE import_batches SET closing_balance = closing_balance + 5 WHERE id = :i", i=batch)
    assert "confirmed_on_suspense" in _checks_on_corrupted(
        "UPDATE transactions SET state = 'confirmed' WHERE id IN (SELECT jl.transaction_id FROM journal_lines jl "
        "JOIN accounts a ON a.id = jl.account_id WHERE a.kind = 'suspense')")
    assert "receipt_entry_without_receipt" in _checks_on_corrupted(
        "UPDATE journal_lines SET bank_entry_id = NULL WHERE transaction_id = :t; "
        "UPDATE transactions SET source = 'receipt' WHERE id = :t", t=line.transaction_id)
    assert "opening_balance" in _checks_on_corrupted("UPDATE accounts SET opening_balance = opening_balance + 1 WHERE opening_balance IS NOT NULL")


def test_life_cycle_keeps_the_books_consistent(client, accounts):
    """Import, match by hand, unmatch, undo, delete and restore, receipts, delete the import, import again."""
    bank = _import(client, accounts)
    first = _imported(client, bank)[0]
    bl = next(ln for ln in first["lines"] if ln["account_id"] == bank)
    step = lambda name: (lambda found: found == [] or (_ for _ in ()).throw(AssertionError(f"after {name}: {found}")))(_issues())  # noqa: E731

    # an entry typed by hand for the same movement, matched with the statement line
    typed = client.post("/api/transactions", json={"date": first["date"], "description": "typed", "lines": [
        {"account_id": bank, "amount": bl["amount"]}, {"account_id": accounts["4100"]["id"], "amount": str(-float(bl["amount"]))}]}).json()
    tl = next(ln for ln in typed["lines"] if ln["account_id"] == bank)
    assert client.post(f"/api/bank-entries/{bl['bank_entry_id']}/link/{tl['id']}").status_code == 200
    step("manual match")

    # undo the match: the merged entry comes back with its statement line
    ev = next(e for e in client.get(f"/api/transactions/{typed['id']}/history").json() if e["can_undo"])
    assert client.post(f"/api/history/{ev['id']}/undo").status_code == 200
    step("undo of the match")

    # unmatch from the statement side
    again = client.get(f"/api/transactions/{typed['id']}").json()
    if any(ln["bank_entry_id"] for ln in again["lines"]):
        client.post("/api/reconcile/unmatch", json={"entry_id": bl["bank_entry_id"]})
    step("unmatch")

    # delete the typed entry, then undo the deletion
    assert client.delete(f"/api/transactions/{typed['id']}").status_code == 200
    step("delete")
    ev = next(e for e in client.get(f"/api/transactions/{typed['id']}/history").json() if e["action"] == "deleted")
    assert client.post(f"/api/history/{ev['id']}/undo").status_code == 200
    step("undo of the delete")

    # a receipt that creates its own entry, then is deleted
    jpg = b"\xff\xd8\xff\xe0" + b"9" * 100
    r = client.post("/api/receipts", files={"files": ("k.jpg", jpg, "image/jpeg")}).json()[0]
    client.patch(f"/api/receipts/{r['id']}", json={"merchant": "Kiosk", "date": "2026-01-20", "total": "3.20", "currency": "CHF"})
    assert client.post(f"/api/receipts/{r['id']}/transaction", json={"payment_account_id": accounts["1000"]["id"] if "1000" in accounts else bank}).status_code == 200
    client.delete(f"/api/receipts/{r['id']}")
    step("receipt created then deleted")

    # an imported entry with a receipt attached, its statement file deleted, then imported again
    imp = _imported(client, bank)[-1]
    r = client.post("/api/receipts", files={"files": ("s.jpg", jpg + b"1", "image/jpeg")}).json()[0]
    client.post(f"/api/receipts/{r['id']}/link", json={"transaction_id": imp["id"]})
    batches = client.get("/api/imports").json()
    for b in batches:
        assert client.delete(f"/api/imports/{b['id']}").status_code == 200
    step("imports deleted")
    assert client.get(f"/api/receipts/{r['id']}").json()["transaction_id"] is None
    _import(client, accounts)
    step("imported again")
    assert json.dumps(_issues(strict=False)) == "[]"


def test_a_change_without_declared_actor_is_refused(client, accounts):
    """Scripts and jobs must say who they act for: the history never guesses."""
    import datetime as dt

    import pytest

    from app.books import entries
    from app.accounting import LineIn
    from app.history import MissingActor, act
    from app.models import Ledger

    lines = lambda: [LineIn(accounts["1020"]["id"], -5), LineIn(accounts["4100"]["id"], 5)]  # noqa: E731
    with SessionLocal() as db:
        ledger = db.get(Ledger, db.execute(text("SELECT id FROM ledgers")).scalar())
        entries.create(db, ledger, date=dt.date(2026, 1, 3), description="script", lines=lines())
        with pytest.raises(MissingActor):
            db.commit()
        db.rollback()
        act(db, "maintenance", note="Fait par un script / done by a script")
        tx = entries.create(db, ledger, date=dt.date(2026, 1, 3), description="script", lines=lines())
        db.commit()
        tid = tx.id
    ev = client.get(f"/api/transactions/{tid}/history").json()[0]
    assert ev["actor"] == "maintenance" and ev["summary"].startswith("Fait par un script")


def test_the_database_refuses_broken_books(client, accounts):
    """Even code that bypasses app/books cannot commit an unbalanced entry, a link to another
    account or amount, or a changed statement line."""
    import pytest
    from sqlalchemy.exc import IntegrityError

    _import(client, accounts)
    with SessionLocal() as db:
        line = db.execute(text("SELECT id, bank_entry_id FROM journal_lines WHERE bank_entry_id IS NOT NULL LIMIT 1")).one()
        other = db.execute(text("SELECT id FROM journal_lines WHERE bank_entry_id IS NULL LIMIT 1")).scalar()
    for sql in ("UPDATE journal_lines SET amount = amount + 1 WHERE id = :i",
                "UPDATE journal_lines SET account_id = (SELECT id FROM accounts WHERE code = '4100' LIMIT 1) WHERE id = :i",
                "UPDATE bank_entries SET amount = amount + 1 WHERE id = :b",
                "DELETE FROM journal_lines WHERE id = :o"):
        with SessionLocal() as db, pytest.raises(IntegrityError):
            db.execute(text(sql), {"i": line.id, "b": line.bank_entry_id, "o": other})
            db.commit()
    assert _issues() == []


def test_unlink_then_link_again_in_one_session(client, accounts):
    """Chained operations (as undo does) must read who holds a statement line from the database,
    not from a cached relationship (found on a copy of real data)."""
    import datetime as dt

    from sqlalchemy import select

    from app.accounting import LineIn
    from app.books import entries, statement
    from app.history import act
    from app.models import BankEntry, JournalLine, Ledger

    bank = _import(client, accounts)
    first = _imported(client, bank)[0]
    bl = next(ln for ln in first["lines"] if ln["account_id"] == bank)
    with SessionLocal() as db:
        act(db, "maintenance")
        ledger = db.get(Ledger, db.execute(text("SELECT id FROM ledgers")).scalar())
        typed = entries.create(db, ledger, date=dt.date.fromisoformat(first["date"]), description="typed",
                               lines=[LineIn(bank, bl["amount"]), LineIn(accounts["4100"]["id"], -float(bl["amount"]))])
        db.flush()
        ln = next(x for x in typed.lines if x.account_id == bank)
        be = db.get(BankEntry, bl["bank_entry_id"])
        statement.link(db, ledger, be, ln)
        statement.unlink(db, ledger, be)
        statement.link(db, ledger, be, db.get(JournalLine, ln.id))
        db.commit()
        assert db.scalar(select(JournalLine.transaction_id).where(JournalLine.bank_entry_id == be.id)) == typed.id
    assert _issues() == []


def _transfer(client, accounts):
    """A bank payment to the card, booked from both statements and merged into one entry."""
    import json

    bank = _import(client, accounts)
    t = _imported(client, bank)[0]
    amt = next(ln["amount"] for ln in t["lines"] if ln["account_id"] == bank)
    card = accounts["2051"]["id"]
    m = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y", "description_columns": ["Text"],
         "amount_mode": "single", "amount_column": "Amount"}
    day = f"{t['date'][8:10]}.{t['date'][5:7]}.{t['date'][:4]}"
    client.post("/api/imports", files={"files": ("card.csv", f"Date;Text;Amount\n{day};Payment;{-float(amt)}\n".encode())},
                data={"account_id": card, "mapping": json.dumps(m)})
    lines = [{"account_id": card if ln["account_id"] != bank else bank, "amount": ln["amount"],
              "bank_entry_id": ln["bank_entry_id"]} for ln in t["lines"]]
    assert client.put(f"/api/transactions/{t['id']}", json={"date": t["date"], "description": "to card", "lines": lines}).status_code == 200
    tx = client.get(f"/api/transactions/{t['id']}").json()
    assert sum(1 for ln in tx["lines"] if ln["bank_entry_id"]) == 2
    return bank, tx


def test_reclassify_keeps_both_statement_lines_of_a_transfer(client, accounts):
    _, tx = _transfer(client, accounts)
    r = client.post(f"/api/transactions/{tx['id']}/reclassify")
    assert r.status_code == 409 and "statement" in r.json()["detail"]
    assert _issues() == []


def test_no_statement_link_on_an_opening_balance(client, accounts):
    bank = _import(client, accounts)
    opening = client.get("/api/transactions", params={"source": "opening"}).json()["items"][0]
    assert client.get(f"/api/transactions/{opening['id']}/match-candidates").json() == []
    first = _imported(client, bank)[0]
    be = next(ln["bank_entry_id"] for ln in first["lines"] if ln["bank_entry_id"])
    line = next(ln["id"] for ln in opening["lines"] if ln["account_id"] == bank)
    assert client.post(f"/api/bank-entries/{be}/link/{line}").status_code in (409, 422)


def test_undo_is_not_offered_when_the_statement_line_is_gone(client, accounts):
    """Unlink a manual match, delete the import: undoing the unlink would point to a deleted line."""
    bank = _import(client, accounts)
    first = _imported(client, bank)[0]
    bl = next(ln for ln in first["lines"] if ln["account_id"] == bank)
    typed = client.post("/api/transactions", json={"date": first["date"], "description": "typed", "lines": [
        {"account_id": bank, "amount": bl["amount"]}, {"account_id": accounts["4100"]["id"], "amount": str(-float(bl["amount"]))}]}).json()
    tl = next(ln for ln in typed["lines"] if ln["account_id"] == bank)
    client.post(f"/api/bank-entries/{bl['bank_entry_id']}/link/{tl['id']}")
    client.post("/api/reconcile/unmatch", json={"entry_id": bl["bank_entry_id"]})
    for b in client.get("/api/imports").json():
        client.delete(f"/api/imports/{b['id']}")
    unlink = next(e for e in client.get(f"/api/transactions/{typed['id']}/history").json() if "déliée" in e["summary"])
    assert unlink["can_undo"] is False
    assert client.post(f"/api/history/{unlink['id']}/undo").status_code in (409, 422)


def test_changing_the_bank_date_setting_is_recorded(client, accounts):
    bank = _import(client, accounts)
    r = client.patch("/api/ledger", json={"settings": {"bank_date": "booking"}}).json()
    assert r["redated"] >= 1
    redated = [e for e in client.get("/api/history").json() if e["action"] == "changed" and "date" in e["summary"]]
    assert len(redated) == r["redated"]
