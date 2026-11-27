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
            "country": "CH", "iban": QR_IBAN, "income_account_code": "3100", "due_days": 20}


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


def test_invoice_sent_is_numbered_booked_and_paid_by_its_reference(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    p = _person(client)
    # settings are checked: a wrong IBAN or an unknown income account is refused
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "iban": "CH00 1234"}}}).status_code == 422
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "income_account_code": "9999"}}}).status_code == 422
    # not configured yet: an invoice cannot be sent
    assert client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "amount": "250"}).status_code == 422
    _setup(client)

    year = dt.date.today().year
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "amount": "250.00",
                                             "description": "Cours de guitare"}).json()
    assert inv["number"] == f"{year}-001" and inv["direction"] == "out" and inv["status"] == "open"
    assert qrbill.qr_reference_valid(inv["reference"]) and inv["party"]["id"] == p
    assert inv["due_date"] == str(dt.date.today() + dt.timedelta(days=20))
    booking = client.get(f"/api/transactions/{inv['transaction_id']}").json()
    pcode = next(v["code"] for v in client.get("/api/accounts").json() if v["id"] == p)
    assert {ln["account_code"]: D(ln["amount"]) for ln in booking["lines"]} == {pcode: D("250.00"), "3100": D("-250.00")}
    second = client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "amount": "40"}).json()
    assert second["number"] == f"{year}-002"
    # system fields of an invoice sent cannot be edited
    client.patch(f"/api/invoices/{inv['id']}", json={"number": "X", "reference": "1"})
    assert client.get(f"/api/invoices/{inv['id']}").json()["number"] == f"{year}-001"

    bill = client.get(f"/api/invoices/{inv['id']}/qr").json()
    assert bill["reference_type"] == "QRR" and D(bill["amount"]) == 250 and bill["svg"].startswith("<svg")
    assert bill["iban"].replace(" ", "") == QR_IBAN and bill["debtor"] == "Alysson Bilat"
    pdf = client.get(f"/api/invoices/{inv['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert client.get("/api/invoices", params={"direction": "out"}).json()[0]["direction"] == "out"
    assert all(i["direction"] == "in" for i in client.get("/api/invoices", params={"direction": "in"}).json())

    # a partial payment carrying the reference is recognised on import
    today = dt.date.today()
    r = _receive(client, a["1020"], "100.00", f"Ref {inv['reference']}", today)
    assert r.new == 1
    inv = client.get(f"/api/invoices/{inv['id']}").json()
    assert inv["status"] == "open" and D(inv["remaining"]) == 150 and len(inv["payments"]) == 1
    assert D(client.get(f"/api/invoices/{inv['id']}/qr").json()["amount"]) == 150  # the QR asks for the rest
    _receive(client, a["1020"], "150.00", f"Ref {inv['reference']}", today)
    inv = client.get(f"/api/invoices/{inv['id']}").json()
    assert inv["status"] == "paid" and D(inv["remaining"]) == 0

    # the client's open items: the invoice, settled by its two payments
    v = client.get(f"/api/open-items/{p}").json()
    item = next(i for i in v["invoices"] if i["invoice_id"] == inv["id"])
    assert item["status"] == "paid" and len(item["lines"]) == 3 and D(item["open"]) == 0
    assert D(v["balance"]) == 40  # the second invoice

    # without the reference: someone else paying that amount is left to classify; the client paying
    # exactly what the invoice asks is recognised (as for bills to pay: amount and name, one invoice fits)
    _receive(client, a["1020"], "40.00", "merci", today, payer="Someone Else")
    assert client.get(f"/api/invoices/{second['id']}").json()["status"] == "open"
    _receive(client, a["1020"], "40.00", "merci!", today)
    assert client.get(f"/api/invoices/{second['id']}").json()["status"] == "paid"


def test_plain_iban_gives_a_creditor_reference(client, accounts):
    p = _person(client)
    _setup(client, iban=IBAN)
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p, "amount": "10"}).json()
    assert inv["reference"].startswith("RF") and qrbill.creditor_reference_valid(inv["reference"])
    assert client.get(f"/api/invoices/{inv['id']}/qr").json()["reference_type"] == "SCOR"
    # a bill to pay cannot be matched by hand: it is settled through its invoice
    line = next(ln["id"] for ln in client.get(f"/api/transactions/{inv['transaction_id']}").json()["lines"]
                if ln["account_id"] == p)
    pay = _entry(client, "2026-11-20", "paid", [(accounts["1020"]["id"], "10"), (p, "-10")])
    assert client.post("/api/open-items/match", json={"line_ids": [line, _line(pay, p)]}).status_code == 409
