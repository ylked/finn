"""Card payments announced by e-mail: Resend's webhook, reading, booking."""

import base64
import datetime as dt
import json
import time
from decimal import Decimal

import pytest

from app import resend
from app.ai import card_mail as reader
from app.books.card_mail import body_text
from app.config import get_settings
from app.db import SessionLocal
from app.models import InboundEmail
from app.worker import _mail_one

D = Decimal
KEY = "whsec_" + base64.b64encode(b"finn-test-secret-finn-test").decode()
ALIAS = "ubs-x7k2@alias.example"
TODAY = dt.date.today()


@pytest.fixture()
def mail(client, accounts, monkeypatch):
    """Send an e-mail through the webhook and process it; returns it as /api/mail shows it."""
    s = get_settings()
    monkeypatch.setattr(s, "resend_api_key", "re_test")
    monkeypatch.setattr(s, "ai_base_url", "http://ai")
    monkeypatch.setattr(s, "ai_text_model", "m")
    monkeypatch.setattr(resend, "secret", resend._Secret())
    monkeypatch.setattr(resend, "find_webhook", lambda: {"signing_secret": KEY})
    card = next(a["id"] for a in accounts.values() if a["kind"] == "credit_card" and not a["is_group"])
    r = client.patch("/api/ledger", json={"settings": {"card_mail": {"address": ALIAS.upper(), "account_id": card}}})
    assert r.status_code == 200, r.text

    def send(email_id, answer=None, text="", **full):
        monkeypatch.setattr(resend, "received_email", lambda _id: {"text": text, **full})
        monkeypatch.setattr(reader, "chat_json", lambda model, messages: answer)
        assert post(client, email_id).status_code == 200
        with SessionLocal() as db:
            ids = [m.id for m in db.query(InboundEmail).filter_by(status="pending")]
        for i in ids:
            _mail_one(i)
        return client.get("/api/mail").json()["emails"][0]

    send.card = card
    return send


def post(client, email_id, key=KEY, at=None, **data):
    body = json.dumps({"type": "email.received", "data": {
        "email_id": email_id, "from": "bank@example.com", "to": [ALIAS], "received_for": ["finn@x.resend.app"],
        "subject": "Paiement", **data}}).encode()
    ts = str(int(at or time.time()))
    return client.post(resend.WEBHOOK_PATH, content=body, headers={
        "X-Finn": "0", "svix-id": "msg_1", "svix-timestamp": ts,
        "svix-signature": "v1,AAAA v1," + resend.signature(key, "msg_1", ts, body)})


def answer(amount, merchant="Migros", kind="payment", currency="CHF", date=TODAY.isoformat()):
    return {"kind": kind, "amount": amount, "currency": currency, "merchant": merchant, "date": date}


def lines(client, tx_id):
    tx = client.get(f"/api/transactions/{tx_id}").json()
    return tx, {ln["account_id"]: D(ln["amount"]) for ln in tx["lines"]}


def test_signature_follows_the_svix_scheme():
    assert resend.signature(KEY, "msg_p5jXN8AQM9LWM0D4loKWxJek", "1614265330",
                            b'{"test": 2432232314}') == "01G2EXFqnTML+z4lUWIqsicuh5rFRKKkpYMoXHLc60w="


def test_a_payment_becomes_an_entry_on_the_card(client, mail):
    m = mail("e1", answer(1234.5), "Votre carte : CHF 1'234.50 chez Migros")
    assert m["status"] == "booked" and m["error"] is None
    tx, amounts = lines(client, m["transaction_id"])
    assert amounts[mail.card] == D("-1234.50") and tx["description"] == "Migros" and tx["date"] == TODAY.isoformat()
    assert tx["state"] == "unclassified" and tx["ai_status"] == "pending"  # classified like any quick entry
    # announced again (Resend retries): still one e-mail, one entry
    mail("e1", answer(1234.5), "CHF 1'234.50")
    assert len(client.get("/api/mail").json()["emails"]) == 1
    # the same amount again in another e-mail is another payment; a refund goes the other way
    assert mail("e2", answer(1234.5), "CHF 1'234.50")["transaction_id"] != m["transaction_id"]
    r = mail("e3", answer(20, kind="refund"), "CHF 20.00")
    assert lines(client, r["transaction_id"])[1][mail.card] == D("20.00")


def test_a_payment_already_entered_is_not_entered_twice(client, mail):
    tx = client.post("/api/quick", json={"text": "12.50 migros", "account_id": mail.card}).json()
    assert mail("e1", answer(12.5, "Migros Lausanne"), "CHF 12.50")["transaction_id"] == tx["id"]
    assert mail("e2", answer(12.5, "Migros Lausanne"), "CHF 12.50")["transaction_id"] != tx["id"]


def test_what_is_not_a_payment_in_francs_makes_no_entry(client, mail):
    assert mail("e1", {"kind": "other"}, "Votre code")["status"] == "ignored"
    m = mail("e2", answer(9.9, currency="EUR"), "EUR 9.90")
    assert m["status"] == "ignored" and "EUR" in m["error"]
    assert mail("e3", answer(5), "CHF 5.00", authentication={"dmarc": "fail"})["status"] == "ignored"
    assert all(x["transaction_id"] is None for x in client.get("/api/mail").json()["emails"])


def test_an_amount_the_mail_does_not_say_is_refused_and_can_be_retried(client, mail):
    m = mail("e1", answer(99), "CHF 9.90")
    assert m["status"] == "pending" and "99" in m["error"]
    for _ in range(2):
        _mail_one(m["id"])
    assert client.get("/api/mail").json()["emails"][0]["status"] == "failed"
    assert client.post(f"/api/mail/{m['id']}/retry").status_code == 200
    m = mail("e1", answer(9.9), "CHF 9.90")
    assert m["status"] == "booked"
    assert client.post(f"/api/mail/{m['id']}/retry").status_code == 409


def test_only_resend_can_call_the_webhook(client, mail):
    other = "whsec_" + base64.b64encode(b"someone else").decode()
    assert post(client, "x", key=other).status_code == 401
    assert post(client, "x", at=time.time() - 3600).status_code == 401
    assert client.post(resend.WEBHOOK_PATH, content=b"{}", headers={"X-Finn": "0"}).status_code == 401
    # genuine, but for an address no ledger uses
    assert post(client, "x", to=["else@x.resend.app"]).status_code == 200
    assert client.get("/api/mail").json()["emails"] == []


def test_settings_are_checked(client, accounts):
    def save(v):
        return client.patch("/api/ledger", json={"settings": {"card_mail": v}}).status_code
    assert save({"address": "nope", "account_id": accounts["1020"]["id"]}) == 422
    assert save({"address": ALIAS, "account_id": accounts["4100"]["id"]}) == 422
    assert save({"address": ALIAS}) == 422
    assert save({"address": "", "account_id": None}) == 200


def test_html_only_mail_is_read_as_text():
    html = "<html><head><style>p{x:1}</style></head><body><p>CHF&nbsp;12.50</p><table><tr><td>Chez</td><td>Migros</td></tr></table>"
    assert body_text({"html": html}) == "CHF 12.50\nChez Migros"
