"""People: one running account each, their details, the page shared with them, e-mails."""

from decimal import Decimal
from types import SimpleNamespace

from app.books import qrbill

from .test_openitems import CREDITOR, _entry, _line, _setup

D = Decimal


def _contact(client, **data):
    r = client.post("/api/contacts", json={"name": "Alysson Bilat", **data})
    assert r.status_code == 200, r.text
    return r.json()


def test_people_have_one_account_and_their_details(client, accounts):
    c = _contact(client, street="Rue Centrale", building="3", postcode="1003", town="Lausanne",
                 email="alysson@example.ch", phone="079 123 45 67", iban="CH93 0076 2011 6238 5295 7")
    assert c["kind"] == "person" and c["account"]["code"].startswith("1100.") and c["iban"] == "CH9300762011623852957"
    assert D(c["balance"]) == 0 and c["share_url"] is None
    # what cannot be used is refused
    for bad in ({"email": "nope"}, {"iban": "CH00 1234"}, {"country": "Suisse"}, {"kind": "company"}, {"name": ""}):
        assert client.patch(f"/api/contacts/{c['id']}", json=bad).status_code == 422, bad
    # an organisation is told apart from people; renaming renames the account
    c = client.patch(f"/api/contacts/{c['id']}", json={"kind": "organisation", "name": "EPFL"}).json()
    assert c["kind"] == "organisation" and c["account"]["name"] == "EPFL"
    # accounts made before contacts get theirs on first look
    old = client.post("/api/accounts/persons", json={"name": "Luca Di Cosola"}).json()
    assert any(x["account"]["id"] == old["id"] and x["kind"] == "person" for x in client.get("/api/contacts").json())
    assert client.get(f"/api/contacts/account/{old['id']}").json()["name"] == "Luca Di Cosola"
    assert client.get(f"/api/contacts/account/{accounts['1020']['id']}").status_code == 422


def test_a_balance_in_their_favour_is_a_debt_in_the_balance_sheet(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    me_owed, i_owe = _contact(client), _contact(client, name="Luca Di Cosola")
    _entry(client, "2026-03-01", "Courses", [(a["1020"], "-50.00"), (me_owed["account"]["id"], "50.00")])
    _entry(client, "2026-03-02", "Il a payé le resto", [(a["4100"], "80.00"), (i_owe["account"]["id"], "-80.00")])
    bs = client.get("/api/reports/balance-sheet", params={"at": "2026-03-31"}).json()
    assets = {r["code"]: D(r["amount"]) for r in bs["assets"]}
    liabs = {r["code"]: D(r["amount"]) for r in bs["liabilities"]}
    # never netted: 50 owed to me among the assets, 80 I owe among the debts
    assert assets[me_owed["account"]["code"]] == 50 and assets["1100"] == 50
    assert liabs[i_owe["account"]["code"]] == 80 and liabs["2100"] == 80
    assert i_owe["account"]["code"] not in assets and bs["balanced"]
    assert {x["name"]: D(x["balance"]) for x in client.get("/api/contacts").json()} == {
        "Alysson Bilat": 50, "Luca Di Cosola": -80}


def test_shared_page_shows_their_account_and_nothing_else(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    _setup(client, twint="079 111 22 33", email="me@example.ch")
    c = _contact(client, postcode="1003", town="Lausanne", street="Rue Centrale", building="3")
    p = c["account"]["id"]
    other = _contact(client, name="Someone Else")
    buy = _entry(client, "2026-11-01", "Digitec", [(a["1020"], "-58.00"), (p, "58.00")])
    _entry(client, "2026-11-02", "Cinéma", [(a["1020"], "-20.00"), (p, "20.00")])
    _entry(client, "2026-11-03", "Secret", [(a["1020"], "-9.00"), (other["account"]["id"], "9.00")])
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p,
                                             "line_ids": [_line(buy, p)]}).json()
    their = client.post("/api/invoices", json={"direction": "out", "party_account_id": other["account"]["id"],
                                               "line_ids": [i["line_id"] for i in client.get(
                                                   f"/api/open-items/{other['account']['id']}").json()["open"]]}).json()
    # the QR-bill names them with their address
    bill = client.get(f"/api/invoices/{inv['id']}/qr").json()
    assert bill["debtor_lines"] == ["Alysson Bilat", "Rue Centrale 3", "1003 Lausanne"]

    assert client.get("/s/nothing-here").status_code == 404
    c = client.post(f"/api/contacts/{c['id']}/share").json()
    token = c["share_url"].rsplit("/", 1)[1]
    assert len(token) >= 32
    r = client.get(f"/s/{token}", headers={"X-Finn": ""})
    assert r.status_code == 200 and "noindex" in r.headers["x-robots-tag"] and r.headers["cache-control"] == "no-store"
    html = r.text
    assert "Alysson Bilat" in html and "Digitec" in html and "Cinéma" in html and "78.00" in html
    assert inv["number"] in html and "079 111 22 33" in html and "<svg" in html
    assert "Secret" not in html and "Someone Else" not in html
    pdf = client.get(f"/s/{token}/invoices/{inv['id']}.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert client.get(f"/s/{token}/invoices/{their['id']}.pdf").status_code == 404
    # a new link replaces the old; disabling it closes the page
    c2 = client.post(f"/api/contacts/{c['id']}/share").json()
    assert client.get(f"/s/{token}").status_code == 404
    client.delete(f"/api/contacts/{c['id']}/share")
    assert client.get(f"/s/{c2['share_url'].rsplit('/', 1)[1]}").status_code == 404


def test_shared_page_shows_what_settled_what_and_the_receipts_of_what_is_open(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    c = _contact(client)
    p = c["account"]["id"]
    concert = _entry(client, "2026-10-01", "Concert", [(a["1020"], "-60.00"), (p, "60.00")])
    repaid = _entry(client, "2026-10-05", "Remboursement concert", [(a["1020"], "60.00"), (p, "-60.00")])
    open_ = _entry(client, "2026-11-01", "Hôtel Zermatt", [(a["1020"], "-240.00"), (p, "240.00")])
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100

    def doc(tx, name, kind="receipt"):
        client.post("/api/receipts", files={"files": (name, png, "image/png")},
                    data={"transaction_id": str(tx["id"]), "kind": kind})
        return next(d["id"] for d in client.get(f"/api/transactions/{tx['id']}").json()["receipts"]
                    if d["filename"] == name)

    hotel, mine, old = doc(open_, "hotel.png"), doc(open_, "virement.png", "payment"), doc(concert, "concert.png")
    assert client.post("/api/open-items/match", json={"line_ids": [_line(concert, p), _line(repaid, p)]}).status_code == 200
    token = client.post(f"/api/contacts/{c['id']}/share").json()["share_url"].rsplit("/", 1)[1]
    html = client.get(f"/s/{token}").text
    # the settled concert is shown with the payment that cleared it
    settled = html[html.index("Réglé ("):]
    assert settled.index("Concert") < settled.index("Réglé par") < settled.index("Remboursement concert")
    # what is still open links its receipt; my proof of payment and settled items' receipts stay private
    assert f"/s/{token}/documents/{hotel}" in html
    assert f"/documents/{mine}" not in html and f"/documents/{old}" not in html
    f = client.get(f"/s/{token}/documents/{hotel}")
    assert f.status_code == 200 and f.content == png and f.headers["cache-control"] == "no-store"
    assert client.get(f"/s/{token}/documents/{mine}").status_code == 404
    assert client.get(f"/s/{token}/documents/{old}").status_code == 404
    assert client.get(f"/s/wrong-token/documents/{hotel}").status_code == 404


def test_email_an_invoice_with_its_pdf(client, accounts, monkeypatch):
    from app import mailer

    a = {k: v["id"] for k, v in accounts.items()}
    _setup(client, iban="CH9300762011623852957", twint="079 111 22 33", email="me@example.ch")
    c = _contact(client)
    p = c["account"]["id"]
    buy = _entry(client, "2026-11-01", "Digitec", [(a["1020"], "-58.00"), (p, "58.00")])
    inv = client.post("/api/invoices", json={"direction": "out", "party_account_id": p,
                                             "line_ids": [_line(buy, p)], "description": "Écran"}).json()

    d = client.get(f"/api/contacts/{c['id']}/email", params={"invoice_id": inv["id"]}).json()
    assert d["can_send"] is False and d["to"] == ""
    assert d["subject"].startswith(f"Facture {inv['number']}") and "Bonjour Alysson," in d["body"]
    assert "58.00" in d["body"] and qrbill.fmt_reference(inv["reference"]) in d["body"] and "079 111 22 33" in d["body"]
    body = {"to": "alysson@example.ch", "subject": d["subject"], "body": d["body"], "invoice_id": inv["id"]}
    assert client.post(f"/api/contacts/{c['id']}/email", json=body).status_code == 502  # not configured

    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            sent.append(("tls",))

        def login(self, user, password):
            sent.append(("login", user))

        def send_message(self, msg):
            sent.append(("msg", msg))

    cfg = SimpleNamespace(smtp_host="smtp.example.ch", smtp_port=587, smtp_user="me", smtp_password="x",
                          smtp_from="finn@example.ch", smtp_security="starttls")
    monkeypatch.setattr(mailer, "get_settings", lambda: cfg)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    assert client.post(f"/api/contacts/{c['id']}/email", json={**body, "to": "not an address"}).status_code == 422
    r = client.post(f"/api/contacts/{c['id']}/email", json=body)
    assert r.status_code == 200, r.text
    msg = sent[-1][1]
    assert ("tls",) in sent and ("login", "me") in sent
    assert msg["To"] == "alysson@example.ch" and msg["Reply-To"] == "me@example.ch" and "Nima Test" in msg["From"]
    att = [p for p in msg.iter_attachments()]
    assert att[0].get_filename() == f"facture_{inv['number']}.pdf" and att[0].get_content().startswith(b"%PDF")
    # the address is kept, the invoice marked as sent
    assert client.get(f"/api/contacts/{c['id']}").json()["email"] == "alysson@example.ch"
    assert client.get(f"/api/invoices/{inv['id']}").json()["sent_at"]
    # the balance between us, without an invoice
    d = client.get(f"/api/contacts/{c['id']}/email").json()
    assert d["subject"].startswith("Décompte") and "58.00" in d["body"] and "CH93 0076" in d["body"]


def test_settings_check_twint_and_email(client):
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "twint": "12"}}}).status_code == 422
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "email": "x"}}}).status_code == 422
    assert client.patch("/api/ledger", json={"settings": {"invoicing": {**CREDITOR, "twint": "+41 79 111 22 33"}}}).status_code == 200
