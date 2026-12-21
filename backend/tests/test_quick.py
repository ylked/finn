"""Quick entries: an amount and a few words, from the app or dictated to Siri."""

import datetime as dt
from decimal import Decimal

from app.books.quick import parse

from .test_inbox import NO_CSRF, _token

D = Decimal
TODAY = dt.date(2026, 12, 21)


def test_parse_reads_what_dictation_writes():
    cases = {
        "12.50 Migros": ("12.50", "Migros"), "Migros 12,50": ("12.50", "Migros"),
        "12 francs 50 café": ("12.50", "café"), "CHF 8.- parking": ("8.00", "parking"),
        "1'250 chez IKEA": ("1250.00", "IKEA"), "dépense de 30 balles au resto": ("30.00", "resto"),
        "café 4.2": ("4.20", "café"), "12 fr. Coop": ("12.00", "Coop"),
    }
    for text, (amount, words) in cases.items():
        assert parse(text, TODAY)[:2] == (D(amount), words), text
    assert parse("hier 20 kiosque", TODAY) == (D("20.00"), "kiosque", TODAY - dt.timedelta(days=1))
    assert parse("Migros", TODAY)[0] is None


def _lines(client, tx_id):
    tx = client.get(f"/api/transactions/{tx_id}").json()
    return tx, {ln["account_id"]: D(ln["amount"]) for ln in tx["lines"]}


def test_quick_entries_need_only_an_amount_and_a_word(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    # the default payment account: a bank, card or cash account only
    assert client.post("/api/quick", json={"text": "12.50 Migros"}).status_code == 422  # none chosen yet
    assert client.patch("/api/ledger", json={"settings": {"quick_account_id": a["4100"]}}).status_code == 422
    assert client.patch("/api/ledger", json={"settings": {"quick_account_id": a["1020"]}}).status_code == 200
    assert client.get("/api/quick").json()["account_id"] == a["1020"]

    # a category chosen: booked as said
    r = client.post("/api/quick", json={"text": "12.50 Migros", "category_id": a["4100"]}).json()
    assert r["classified"] == "chosen"
    tx, lines = _lines(client, r["id"])
    assert lines == {a["1020"]: D("-12.50"), a["4100"]: D("12.50")} and tx["state"] == "confirmed"
    # next time the merchant is enough: where its last entries went, to review
    assert client.get("/api/quick/guess", params={"text": "migros"}).json()["category_id"] == a["4100"]
    r = client.post("/api/quick", json={"text": "Migros 30", "account_id": a["1000"]}).json()
    tx, lines = _lines(client, r["id"])
    assert r["classified"] == "history" and tx["state"] == "auto"
    assert lines == {a["1000"]: D("-30.00"), a["4100"]: D("30.00")}
    # a rule wins over history; nothing known: the AI classifies it, on suspense meanwhile
    client.post("/api/rules", json={"pattern": "parking", "target_account_id": a["4120"], "direction": "out"})
    assert client.post("/api/quick", json={"text": "parking 4"}).json()["classified"] == "rule"
    r = client.post("/api/quick", json={"text": "9 truc inconnu"}).json()
    tx, _ = _lines(client, r["id"])
    assert r["classified"] == "ai" and tx["state"] == "unclassified" and tx["description"] == "truc inconnu"
    # income, with the amount apart (numbers in the text stay in the description)
    r = client.post("/api/quick", json={"text": "Vente 2 chaises", "amount": "80", "income": True,
                                        "category_id": a["3500"]}).json()
    tx, lines = _lines(client, r["id"])
    assert tx["description"] == "Vente 2 chaises" and lines == {a["1020"]: D("80.00"), a["3500"]: D("-80.00")}
    # no amount, or not a payment account: refused
    assert client.post("/api/quick", json={"text": "Migros"}).status_code == 422
    assert client.post("/api/quick", json={"text": "5 x", "account_id": a["4100"]}).status_code == 422
    # what was entered by hand comes back in one tap
    recent = client.get("/api/quick").json()["recent"]
    assert recent[0]["text"] == "Vente 2 chaises" and recent[0]["income"]
    assert {(x["text"], x["category_id"]) for x in recent} >= {("Migros", a["4100"]), ("parking", a["4120"])}


def test_siri_shortcut_adds_an_expense(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    client.patch("/api/ledger", json={"settings": {"quick_account_id": a["1020"]}})
    h = {**NO_CSRF, "Authorization": f"Bearer {_token(client)}"}
    # dictated text as the body, or JSON naming another account by code
    r = client.post("/api/inbox/expense", content="hier 14 francs 50 kiosque".encode(),
                    headers={**h, "Content-Type": "text/plain"})
    assert r.status_code == 200, r.text
    tx, lines = _lines(client, r.json()["id"])
    assert lines[a["1020"]] == D("-14.50") and tx["description"] == "kiosque"
    assert tx["date"] == (dt.date.today() - dt.timedelta(days=1)).isoformat()
    assert "14.50" in r.json()["message"] and r.json()["url"].endswith(f"/transactions/{tx['id']}")
    r = client.post("/api/inbox/expense", json={"text": "café 4.20", "account": "1000"}, headers=h).json()
    assert _lines(client, r["id"])[1][a["1000"]] == D("-4.20")
    # a token is required, and the text must say how much
    assert client.post("/api/inbox/expense", json={"text": "café 4"}, headers=NO_CSRF).status_code == 403
    assert client.post("/api/inbox/expense", json={"text": "café"}, headers=h).status_code == 422
