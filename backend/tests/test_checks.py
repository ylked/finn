from decimal import Decimal

from .test_accounting import camt_files


def _bank(client, accounts):
    bank = accounts["1020"]["id"]
    client.patch(f"/api/accounts/{bank}", json={"iban": "CH690027427423101840J"})
    client.post("/api/imports", files=camt_files())
    return bank


def _acc(checks, bank):
    return next(a for a in checks["accounts"] if a["account_id"] == bank)


def test_books_check_flags_and_fixes_entries_missing_from_the_statement(client, accounts):
    bank = _bank(client, accounts)
    a = _acc(client.get("/api/reports/checks").json(), bank)
    assert a["last_date"] and a["unbooked_count"] == 0 and a["unbacked_count"] == 0
    base = a["unbacked_count"]

    # an imported card payment, also typed by hand: flagged as a duplicate of the statement line
    imported = client.get("/api/transactions", params={"source": "imported", "account_id": bank}).json()["items"]
    t = next(x for x in imported if any(Decimal(ln["amount"]) < 0 and ln["account_id"] == bank for ln in x["lines"]))
    amt = next(Decimal(ln["amount"]) for ln in t["lines"] if ln["account_id"] == bank)
    other = accounts["4100"]["id"]
    dup = client.post("/api/transactions", json={"date": t["date"], "description": "typed again", "lines": [
        {"account_id": bank, "amount": str(amt)}, {"account_id": other, "amount": str(-amt)}]}).json()
    a = _acc(client.get("/api/reports/checks").json(), bank)
    item = next(i for i in a["unbacked"] if i["transaction_id"] == dup["id"])
    assert item["duplicate_of"]["transaction_id"] == t["id"]
    if a["balance"]:
        assert Decimal(str(a["balance"]["difference"])) == amt

    # "keep the statement's": the typed one goes
    assert client.delete(f"/api/transactions/{dup['id']}", params={"keep": t["id"]}).json()["ok"]
    assert client.get(f"/api/transactions/{t['id']}").status_code == 200
    assert _acc(client.get("/api/reports/checks").json(), bank)["unbacked_count"] == base

    # a movement that will never be on the statement can be confirmed as such
    # (dated well before the statement's end, inside the period: a recent one would just be in transit)
    import datetime as dt

    day = dt.date.fromisoformat(a["first_date"]) + dt.timedelta(days=1)
    cash = client.post("/api/transactions", json={"date": str(day), "description": "fee kept off statement", "lines": [
        {"account_id": bank, "amount": "-3.00"}, {"account_id": other, "amount": "3.00"}]}).json()
    assert _acc(client.get("/api/reports/checks").json(), bank)["unbacked_count"] == base + 1
    r = client.put(f"/api/transactions/{cash['id']}/off-statement", json={"value": True}).json()
    assert r["off_statement"] and r["reconciled"]
    assert _acc(client.get("/api/reports/checks").json(), bank)["unbacked_count"] == base


def test_gaps_between_statements():
    import datetime as dt

    from app.checks import _gaps
    from app.models import ImportBatch

    d = dt.date
    b = [ImportBatch(id=1, from_date=d(2026, 1, 1), to_date=d(2026, 1, 31), opening_balance=Decimal(0), closing_balance=Decimal(100)),
         ImportBatch(id=2, from_date=d(2026, 2, 1), to_date=d(2026, 2, 28), opening_balance=Decimal(100), closing_balance=Decimal(50)),
         ImportBatch(id=3, from_date=d(2026, 4, 1), to_date=d(2026, 4, 30), opening_balance=Decimal(80), closing_balance=Decimal(10))]
    gaps = _gaps(b)
    assert len(gaps) == 1 and gaps[0]["after"] == d(2026, 2, 28) and gaps[0]["missing_amount"] == Decimal(30)
    # balances that follow across a long pause: no gap
    b[2].opening_balance = Decimal(50)
    assert _gaps(b) == []


def test_entries_just_before_the_statement_end_are_in_transit(client, accounts):
    """A card payment reaches the bank days after the purchase: an entry dated within the matching
    window before the last statement's end waits for the next one; older ones are problems."""
    import datetime as dt

    bank = _bank(client, accounts)
    a = _acc(client.get("/api/reports/checks").json(), bank)
    last = dt.date.fromisoformat(a["last_date"])
    before = Decimal(str(a["balance"]["difference"])) if a["balance"] else None
    other = accounts["4100"]["id"]

    def entry(day, amt):
        return client.post("/api/transactions", json={"date": str(day), "description": "receipt", "lines": [
            {"account_id": bank, "amount": amt}, {"account_id": other, "amount": str(-Decimal(amt))}]}).json()

    recent = entry(last - dt.timedelta(days=1), "-12.34")
    a = _acc(client.get("/api/reports/checks").json(), bank)
    assert a["unbacked_count"] == 0 and any(i["transaction_id"] == recent["id"] for i in a["waiting"])
    if a["balance"]:
        assert Decimal(str(a["balance"]["difference"])) == before and Decimal(str(a["balance"]["in_transit"])) == Decimal("-12.34")
    month = a["last_date"][:7]
    m = client.get(f"/api/reconcile/{bank}", params={"month": month}).json()
    assert next(b for b in m["books"] if b["id"] == recent["id"])["in_transit"]

    old = entry(dt.date.fromisoformat(a["first_date"]) + dt.timedelta(days=1), "-5.00")
    a = _acc(client.get("/api/reports/checks").json(), bank)
    assert [i["transaction_id"] for i in a["unbacked"]] == [old["id"]]
