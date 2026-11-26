from decimal import Decimal

from .test_accounting import camt_files


def _setup(client, accounts):
    bank = accounts["1020"]["id"]
    client.patch(f"/api/accounts/{bank}", json={"iban": "CH690027427423101840J"})
    client.post("/api/imports", files=camt_files())
    return bank


def _first_imported(client, bank):
    items = client.get("/api/transactions", params={"source": "imported", "account_id": bank, "limit": 500}).json()["items"]
    return sorted(items, key=lambda t: (t["date"], t["id"]))[0]


def test_statements_reconcile_and_register(client, accounts):
    bank = _setup(client, accounts)
    st = client.get(f"/api/accounts/{bank}/statements").json()
    assert st["months"], st
    m = st["months"][-1]  # oldest month
    assert m["lines"] > 0 and m["files"] and m["unbooked"] == 0
    # one file, opened with its lines and what each was booked as
    f = client.get(f"/api/imports/{m['files'][0]['id']}/entries").json()
    assert f["entries"] and all(e["transaction"] for e in f["entries"])

    r = client.get(f"/api/reconcile/{bank}", params={"month": m["month"]}).json()
    assert len(r["statement"]) == m["lines"] and all(s["transaction"] for s in r["statement"])
    if r["has_balance"]:
        assert Decimal(str(r["closing"]["difference"])) == 0

    reg = client.get(f"/api/accounts/{bank}/register", params={"start": m["start"], "end": m["end"]}).json()
    assert reg["rows"] and reg["first_difference"] is None, reg["days"][:3]
    # the running balance ends on the books balance
    assert Decimal(str(reg["rows"][-1]["balance"])) == Decimal(str(m["books"])) or m["end"] > str(st["last_date"])


def test_manual_match_unmatch_and_history_undo(client, accounts):
    bank = _setup(client, accounts)
    t = _first_imported(client, bank)
    bank_line = next(ln for ln in t["lines"] if ln["account_id"] == bank)
    amt = Decimal(bank_line["amount"])
    # the same movement typed by hand: shows on the books side, with the statement line as candidate
    typed = client.post("/api/transactions", json={"date": t["date"], "description": "typed", "lines": [
        {"account_id": bank, "amount": str(amt)}, {"account_id": accounts["4100"]["id"], "amount": str(-amt)}]}).json()
    month = t["date"][:7]
    r = client.get(f"/api/reconcile/{bank}", params={"month": month}).json()
    b = next(x for x in r["books"] if x["id"] == typed["id"])
    cand = b["candidates"][0]
    assert cand["entry_id"] == bank_line["bank_entry_id"] and cand["booked_as"]["id"] == t["id"]

    # match by hand: the statement's own entry is merged away
    line_id = next(ln["id"] for ln in typed["lines"] if ln["account_id"] == bank)
    client.post(f"/api/bank-entries/{cand['entry_id']}/link/{line_id}")
    assert client.get(f"/api/transactions/{t['id']}").status_code == 404
    hist = client.get(f"/api/transactions/{t['id']}/history").json()
    assert hist[0]["action"] == "deleted" and "#" in hist[0]["summary"]
    assert any(e["actor"] == "import" and e["action"] == "created" for e in hist), hist

    # unmatch: the statement line gets its own entry again
    r2 = client.post("/api/reconcile/unmatch", json={"entry_id": cand["entry_id"]}).json()
    assert r2["transaction_id"]
    h2 = client.get(f"/api/transactions/{typed['id']}/history").json()
    assert "déliée" in h2[0]["summary"]

    # undo the last change of the typed entry (the unlink) is refused while the line is used elsewhere
    assert h2[0]["can_undo"] is False
    # but a plain change can be undone
    client.put(f"/api/transactions/{typed['id']}", json={"date": typed["date"], "description": "renamed", "lines": [
        {"account_id": ln["account_id"], "amount": ln["amount"]} for ln in typed["lines"]]})
    h3 = client.get(f"/api/transactions/{typed['id']}/history").json()
    assert h3[0]["can_undo"] and h3[0]["actor"] == "user"
    client.post(f"/api/history/{h3[0]['id']}/undo")
    assert client.get(f"/api/transactions/{typed['id']}").json()["description"] == "typed"
    # the rename had matched the statement line again (merging its entry away): the undo gives it back
    back = client.get(f"/api/transactions/{r2['transaction_id']}")
    assert back.status_code == 200 and any(ln["bank_entry_id"] == cand["entry_id"] for ln in back.json()["lines"])
    # the ledger-wide audit trail
    latest = {e["transaction_id"] for e in client.get("/api/history").json()[:2]}
    assert latest == {typed["id"], r2["transaction_id"]}


def test_closed_period_is_locked(client, accounts):
    bank = _setup(client, accounts)
    st = client.get(f"/api/accounts/{bank}/statements").json()
    last = st["last_date"]
    r = client.put(f"/api/accounts/{bank}/reconciled-until", json={"date": last})
    assert r.status_code == 200, r.text
    t = _first_imported(client, bank)
    # nothing on or before the closing date can change on that account
    r = client.post("/api/transactions", json={"date": t["date"], "description": "late", "lines": [
        {"account_id": bank, "amount": "-1.00"}, {"account_id": accounts["4100"]["id"], "amount": "1.00"}]})
    assert r.status_code == 409 and "rapproché" in r.json()["detail"]
    assert client.delete(f"/api/transactions/{t['id']}").status_code in (409,)
    # the category side of an entry stays editable
    other = next(ln for ln in t["lines"] if ln["account_id"] != bank)
    lines = [{"account_id": ln["account_id"], "amount": ln["amount"], "bank_entry_id": ln["bank_entry_id"]} for ln in t["lines"]]
    for ln in lines:
        if ln["account_id"] == other["account_id"]:
            ln["account_id"] = accounts["4100"]["id"]
    assert client.put(f"/api/transactions/{t['id']}", json={"date": t["date"], "description": t["description"], "lines": lines}).status_code == 200
    # reopen
    assert client.put(f"/api/accounts/{bank}/reconciled-until", json={"date": None}).json()["reconciled_until"] is None
    r = client.post("/api/transactions", json={"date": t["date"], "description": "late", "lines": [
        {"account_id": bank, "amount": "-1.00"}, {"account_id": accounts["4100"]["id"], "amount": "1.00"}]})
    assert r.status_code == 200
    # closing is refused while something does not agree
    r = client.put(f"/api/accounts/{bank}/reconciled-until", json={"date": last})
    assert r.status_code == 409
