"""Open items (who owes what, and what settled it) and invoices sent with a Swiss QR-bill."""

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.books import qrbill

D = Decimal
QR_IBAN = "CH4431999123000889012"  # the QR-IBAN of the Swiss implementation guidelines' examples
IBAN = "CH9300762011623852957"
CREDITOR = {"name": "Nima Test", "street": "Rue du Lac", "building": "12", "postcode": "1000", "town": "Lausanne",
            "country": "CH", "iban": QR_IBAN, "due_days": 20}


def _person(client, name="Alysson Bilat"):
    return client.post("/api/accounts/persons", json={"name": name}).json()["id"]


def _entry(client, date, desc, lines):
    r = client.post("/api/transactions", json={"date": date, "description": desc, "lines": [
        {"account_id": a, "amount": str(v)} for a, v in lines]})
    assert r.status_code == 200, r.text
    return r.json()


def _line(tx, account_id):
    return next(ln["id"] for ln in tx["lines"] if ln["account_id"] == account_id)


# ----------------------------------------------------------------------------- QR-bill data
def test_references_and_payload_follow_the_standard():
    # the guidelines' examples
    assert qrbill.qr_reference_valid("210000000003139471430009017")
    assert qrbill.creditor_reference("539007547034") == "RF18539007547034"
    assert qrbill.is_qr_iban(QR_IBAN) and not qrbill.is_qr_iban(IBAN)
    assert qrbill.iban_valid(QR_IBAN) and not qrbill.iban_valid("CH4431999123000889013")
    ref = qrbill.qr_reference("2026-007")
    assert len(ref) == 27 and qrbill.qr_reference_valid(ref)
    assert qrbill.fmt_reference("210000000003139471430009017") == "21 00000 00003 13947 14300 09017"

    cred = qrbill.Address(**{k: CREDITOR[k] for k in qrbill.ADDRESS_FIELDS})
    data = qrbill.payload(QR_IBAN, cred, D("125.5"), "CHF", "QRR", ref, "Facture 2026-007")
    f = data.split("\r\n")
    assert len(f) == 31 and f[:3] == ["SPC", "0200", "1"] and f[-1] == "EPD"
    p = qrbill.decode_payload(data)
    assert p["iban"] == QR_IBAN and p["creditor"][0] == "S" and p["amount"] == "125.50" and p["currency"] == "CHF"
    assert p["ref_type"] == "QRR" and p["reference"] == ref and p["debtor"] == [""] * 7
    # a QR reference needs a QR-IBAN, a creditor reference a plain one
    with pytest.raises(qrbill.QrBillError):
        qrbill.payload(IBAN, cred, D(1), "CHF", "QRR", ref)
    with pytest.raises(qrbill.QrBillError):
        qrbill.payload(QR_IBAN, cred, D(1), "CHF", "SCOR", qrbill.creditor_reference("1"))
    svg = qrbill.qr_svg(data)
    assert svg.startswith("<svg") and 'width="46mm"' in svg


# ----------------------------------------------------------------------------- matching
def test_a_payment_settles_the_items_it_pays(client, accounts):
    """She pays 125: her share of a purchase (58) and of a cost to be invoiced later (67)."""
    a = {k: v["id"] for k, v in accounts.items()}
    p = _person(client)
    buy = _entry(client, "2026-11-01", "Digitec", [(a["1020"], "-137.90"), (a["4100"], "79.90"), (p, "58.00")])
    paid = _entry(client, "2026-10-30", "TWINT Alysson", [(a["1020"], "125.00"), (p, "-125.00")])
    later = _entry(client, "2026-11-18", "Voiture Europa-Park", [(a["2000"], "-67.00"), (p, "67.00")])

    v = client.get(f"/api/open-items/{p}").json()
    assert D(v["balance"]) == 0 and len(v["open"]) == 3
    assert v["suggestions"] and set(v["suggestions"][0]["line_ids"]) == {_line(buy, p), _line(paid, p), _line(later, p)}
    o = client.get("/api/open-items").json()
    assert next(x for x in o["accounts"] if x["account_id"] == p)["open_lines"] == 3

    r = client.post("/api/open-items/match", json={"line_ids": v["suggestions"][0]["line_ids"]})
    assert r.status_code == 200
    v = client.get(f"/api/open-items/{p}").json()
    assert not v["open"] and not v["partial"] and len(v["settled"]) == 1 and v["settled"][0]["closed"]
    assert all(x["account_id"] != p for x in client.get("/api/open-items").json()["accounts"])
    h = client.get(f"/api/transactions/{paid['id']}/history").json()
    assert "matched" in h[0]["summary"] or "Rapproch" in h[0]["summary"]

    # editing an entry keeps its match (the line stays on the account)
    r = client.put(f"/api/transactions/{buy['id']}", json={"date": "2026-11-01", "description": "Digitec Galaxus",
                                                           "lines": [{"account_id": ln["account_id"], "amount": ln["amount"]}
                                                                     for ln in buy["lines"]]})
    assert r.status_code == 200
    assert len(client.get(f"/api/open-items/{p}").json()["settled"]) == 1

    # undoing the match on the payment: its items are open again
    client.post(f"/api/history/{h[0]['id']}/undo")
    v = client.get(f"/api/open-items/{p}").json()
    assert len(v["open"]) == 3 and not v["settled"]

    # a partial payment leaves the rest open
    ids = {x["transaction_id"]: x["line_id"] for x in v["open"]}  # (the edit made new lines)
    r = client.post("/api/open-items/match", json={"line_ids": [ids[paid["id"]], ids[buy["id"]]]})
    assert r.status_code == 200, r.text
    r = r.json()
    v = client.get(f"/api/open-items/{p}").json()
    assert len(v["partial"]) == 1 and D(v["partial"][0]["open"]) == D("-67.00")  # she paid 67 in advance
    assert client.delete(f"/api/open-items/match/{r['match_id']}").status_code == 200
    assert len(client.get(f"/api/open-items/{p}").json()["open"]) == 3


def test_matching_refuses_what_does_not_settle(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    p, q = _person(client), _person(client, "Someone Else")
    x = _entry(client, "2026-11-01", "share", [(a["1020"], "-20"), (p, "20")])
    y = _entry(client, "2026-11-02", "paid", [(a["1020"], "20"), (q, "-20")])
    z = _entry(client, "2026-11-03", "share 2", [(a["1020"], "-5"), (p, "5")])
    assert client.post("/api/open-items/match", json={"line_ids": [_line(x, p), _line(y, q)]}).status_code == 409
    assert client.post("/api/open-items/match", json={"line_ids": [_line(x, p), _line(z, p)]}).status_code == 409
    bank = client.post("/api/open-items/match", json={"line_ids": [_line(x, a["1020"]), _line(z, a["1020"])]})
    assert bank.status_code == 409
    assert client.get(f"/api/open-items/{a['1020']}").status_code == 409

    # the database refuses a match across accounts, whatever the code does
    from app.db import SessionLocal

    with SessionLocal() as db:
        db.execute(text("UPDATE journal_lines SET match_id = 999 WHERE id IN (:a, :b)"),
                   {"a": _line(x, p), "b": _line(y, q)})
        with pytest.raises(Exception, match="match 999"):
            db.commit()


# ----------------------------------------------------------------------------- invoices sent
def _setup(client, **over):
    r = client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, **over}}})
    assert r.status_code == 200, r.text


def _receive(client, ledger_account, amount, remittance, date, payer="BILAT, ALYSSON"):
    """A statement line of money received, as the camt import stores it."""
    from app.books.statement import import_statement, sha256
    from app.db import SessionLocal
    from app.history import act
    from app.importers.camt053 import ParsedEntry
    from app.models import Account, Ledger

    with SessionLocal() as db:
        act(db, "import")
        acc = db.get(Account, ledger_account)
        ledger = db.get(Ledger, acc.ledger_id)
        e = ParsedEntry(booking_date=date, value_date=date, amount=D(amount), currency="CHF",
                        description="Credit QR-bill", counterparty=payer, remittance_info=remittance,
                        dedup_key=f"t:{remittance}:{amount}", raw={"r": remittance, "a": amount})
        r = import_statement(db, ledger, acc, kind="camt053", filename="p.xml",
                             file_hash=sha256(f"{remittance}{amount}".encode()), rows=[e])
        db.commit()
        return r


def _count_tx(client):
    return client.get("/api/transactions", params={"limit": 1}).json()["total"]


def test_invoice_asks_a_person_for_what_is_on_their_account(client, accounts):
    """The advances made for her are invoiced as they are: nothing is booked, no income appears."""
    a = {k: v["id"] for k, v in accounts.items()}
    p, other = _person(client), _person(client, "Someone Else")
    buy = _entry(client, "2026-11-01", "Digitec", [(a["1020"], "-137.90"), (a["4100"], "79.90"), (p, "58.00")])
    car = _entry(client, "2026-11-18", "Voiture Europa-Park", [(a["2000"], "-67.00"), (p, "67.00")])
    cafe = _entry(client, "2026-11-20", "Café", [(a["1020"], "-20.00"), (p, "20.00")])
    paid = _entry(client, "2026-11-21", "TWINT", [(a["1020"], "15.00"), (p, "-15.00")])
    elsewhere = _entry(client, "2026-11-21", "share", [(a["1020"], "-9.00"), (other, "9.00")])
    lines = [_line(buy, p), _line(car, p)]
    body = {"direction": "out", "party_account_id": p, "line_ids": lines, "description": "Europa-Park"}

    # settings are checked; without them no invoice can be sent
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "iban": "CH00 1234"}}}).status_code == 422
    assert client.post("/api/invoices", json=body).status_code == 422
    _setup(client)

    # only what she owes, on her account, not already invoiced or settled
    for bad in ([_line(paid, p)], [_line(elsewhere, other)], [_line(buy, a["1020"])]):
        assert client.post("/api/invoices", json={**body, "line_ids": bad}).status_code == 422
    m = client.post("/api/open-items/match", json={"line_ids": [_line(cafe, p), _line(paid, p)]}).json()
    assert client.post("/api/invoices", json={**body, "line_ids": [_line(cafe, p)]}).status_code == 422
    client.delete(f"/api/open-items/match/{m['match_id']}")

    n_tx, before = _count_tx(client), client.get(f"/api/open-items/{p}").json()["balance"]
    year = dt.date.today().year
    inv = client.post("/api/invoices", json=body).json()
    assert inv["number"] == f"{year}-001" and inv["status"] == "open" and inv["transaction_id"] is None
    assert D(inv["amount"]) == D("125.00") and D(inv["remaining"]) == D("125.00")
    assert [i["line_id"] for i in inv["items"]] == lines and qrbill.qr_reference_valid(inv["reference"])
    assert inv["due_date"] == str(dt.date.today() + dt.timedelta(days=20))
    assert _count_tx(client) == n_tx  # nothing booked
    assert client.get(f"/api/open-items/{p}").json()["balance"] == before
    assert all(ln["account_code"] != "3100" for ln in client.get(f"/api/transactions/{buy['id']}").json()["lines"])
    assert client.post("/api/invoices", json={**body, "line_ids": [lines[0]]}).status_code == 422  # already invoiced

    v = client.get(f"/api/open-items/{p}").json()
    assert {x["transaction_id"] for x in v["open"]} == {cafe["id"], paid["id"]}
    assert v["invoices"][0]["invoice_id"] == inv["id"] and D(v["invoices"][0]["open"]) == 125

    # only the texts and dates of an invoice sent can change
    client.patch(f"/api/invoices/{inv['id']}", json={"number": "X", "amount": "1", "due_date": "2027-01-31"})
    got = client.get(f"/api/invoices/{inv['id']}").json()
    assert got["number"] == f"{year}-001" and D(got["amount"]) == 125 and got["due_date"] == "2027-01-31"

    # its amount follows the entries it bills
    r = client.put(f"/api/transactions/{buy['id']}", json={"date": "2026-11-01", "description": "Digitec", "lines": [
        {"account_id": a["1020"], "amount": "-137.90"}, {"account_id": a["4100"], "amount": "77.90"},
        {"account_id": p, "amount": "60.00"}]})
    assert r.status_code == 200
    assert D(client.get(f"/api/invoices/{inv['id']}").json()["amount"]) == D("127.00")

    bill = client.get(f"/api/invoices/{inv['id']}/qr").json()
    assert bill["reference_type"] == "QRR" and D(bill["amount"]) == 127 and bill["debtor"] == "Alysson Bilat"
    pdf = client.get(f"/api/invoices/{inv['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    # payments carrying the reference are recognised on import, a partial one included
    today = dt.date.today()
    _receive(client, a["1020"], "100.00", f"Ref {inv['reference']}", today)
    inv = client.get(f"/api/invoices/{inv['id']}").json()
    assert inv["status"] == "open" and D(inv["remaining"]) == 27 and len(inv["payments"]) == 1
    assert D(client.get(f"/api/invoices/{inv['id']}/qr").json()["amount"]) == 27  # the QR asks for the rest
    _receive(client, a["1020"], "27.00", f"Ref {inv['reference']}", today)
    inv = client.get(f"/api/invoices/{inv['id']}").json()
    assert inv["status"] == "paid" and D(inv["remaining"]) == 0
    item = client.get(f"/api/open-items/{p}").json()["invoices"][0]
    assert item["status"] == "paid" and len(item["lines"]) == 4 and D(item["open"]) == 0

    # deleting an invoice puts its entries back among the open items
    second = client.post("/api/invoices", json={**body, "line_ids": [_line(cafe, p)]}).json()
    assert second["number"] == f"{year}-002"
    assert client.delete(f"/api/invoices/{second['id']}").status_code == 200
    assert cafe["id"] in {x["transaction_id"] for x in client.get(f"/api/open-items/{p}").json()["open"]}


def test_plain_iban_gives_a_creditor_reference(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    p = _person(client)
    share = _entry(client, "2026-11-01", "share", [(a["1020"], "-10"), (p, "10")])
    _setup(client, iban=IBAN)
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "line_ids": [_line(share, p)]}).json()
    assert inv["reference"].startswith("RF") and qrbill.creditor_reference_valid(inv["reference"])
    assert client.get(f"/api/invoices/{inv['id']}/qr").json()["reference_type"] == "SCOR"
    # an invoiced entry is settled through its invoice, not matched by hand
    pay = _entry(client, "2026-11-20", "paid", [(a["1020"], "10"), (p, "-10")])
    assert client.post("/api/open-items/match", json={"line_ids": [_line(share, p), _line(pay, p)]}).status_code == 409


def test_payment_received_by_hand_settles_the_invoice(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    p = _person(client)
    share = _entry(client, "2026-11-01", "share", [(a["1020"], "-30"), (p, "30")])
    _setup(client)
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "line_ids": [_line(share, p)]}).json()
    r = client.post(f"/api/invoices/{inv['id']}/pay", json={"account_id": a["1020"], "date": "2026-11-25"})
    assert r.status_code == 200 and r.json()["status"] == "paid"
    pay = r.json()["payments"][0]["transaction"]
    assert {ln["account_id"]: D(ln["amount"]) for ln in pay["lines"]} == {a["1020"]: D("30"), p: D("-30")}
    assert D(client.get(f"/api/open-items/{p}").json()["balance"]) == 0
