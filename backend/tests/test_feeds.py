"""Bank feeds: transactions read online, entered until their statement arrives."""

import datetime as dt
import json
from decimal import Decimal

import httpx
import pytest

from app import vault
from app.db import SessionLocal
from app.integrations import INTEGRATIONS, IntegrationError, RemoteAccount, RemoteConnection, RemoteTransaction, magicheidi
from app.models import Feed
from app.worker import _feed_one

from .conftest import DATA
from .test_accounting import camt_files

D = Decimal
IBAN = "CH8800999000123456789"
MAP = json.dumps({IBAN: "new"})


class Fake:
    """The service, listing what a test says."""

    kind, name, secret_help = "magicheidi", "Magic Heidi", {"fr": "", "en": ""}

    def __init__(self):
        self.listed, self.error, self.down = [], None, False

    def connections(self, secret):
        if secret != "good-key":
            raise IntegrationError("refused")
        return [RemoteConnection("c1", "Banque Exemple", [RemoteAccount(IBAN, "Courant")], None, self.error)]

    def transactions(self, secret, connection_id):
        if self.down:
            raise IntegrationError("down")
        return [RemoteTransaction(dt.date.fromisoformat(d), D(a), c, label) for d, a, label, c in
                ((*x, "CHF")[:4] for x in self.listed)]


@pytest.fixture()
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setitem(INTEGRATIONS, "magicheidi", f)
    return f


def connect(client, accounts, **kw):
    r = client.post("/api/feeds", json={"kind": "magicheidi", "secret": "good-key", "remote_id": "c1",
                                        "account_id": accounts["1020"]["id"], **kw})
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    with SessionLocal() as db:  # as if connected before the invented statements (January 2026)
        db.get(Feed, fid).start_date = dt.date(2026, 1, 1)
        db.commit()
    return fid


def sync(client, fid):
    _feed_one(fid)
    return next(f for f in client.get("/api/feeds").json()["feeds"] if f["id"] == fid)


def entries(client, **params):
    items = client.get("/api/transactions", params={"limit": 200, **params}).json()["items"]
    return [t for t in items if t["source"] != "opening"]


def as_listed(*days):
    """What the service lists for days of the invented statements: booking date, amount, a short label."""
    from app.importers import camt053

    return [(str(e.booking_date), str(e.amount), e.counterparty or e.description) for p in sorted(DATA.glob("*.xml"))
            for st in camt053.parse(p.read_bytes()) for e in st.entries if not days or p.stem[-2:] in days]


def test_statements_take_over_what_the_feed_entered(client, accounts, fake):
    client.post("/api/rules", json={"pattern": "migros", "target_account_id": accounts["4100"]["id"], "direction": "out"})
    fid = connect(client, accounts)
    fake.listed = as_listed()
    f = sync(client, fid)
    assert f["counts"] == {"booked": 24} and f["error"] is None and f["last_sync_at"]
    before = entries(client)
    assert {t["source"] for t in before} == {"feed"} and len(before) == 24
    assert all(t["state"] == "auto" for t in before if "Migros" in t["description"])
    # listed again: nothing new
    sync(client, fid)
    assert len(entries(client)) == 24

    # one is reviewed by the user, with their own words
    mine = next(t for t in before if "Pharmacie" in t["description"])
    bank = accounts["1020"]["id"]
    client.put(f"/api/transactions/{mine['id']}", json={"date": mine["date"], "description": "Sirop", "lines": [
        {"account_id": bank, "amount": "-23.60"}, {"account_id": accounts["4310"]["id"], "amount": "23.60"}]})

    client.patch(f"/api/accounts/{bank}", json={"iban": IBAN})
    r = client.post("/api/imports", files=camt_files()).json()
    assert sum(x["new"] for x in r["results"]) == sum(x["matched"] for x in r["results"]) == 24
    after = entries(client)
    assert {t["id"] for t in after} == {t["id"] for t in before}  # the same entries...
    assert {t["source"] for t in after} == {"bank"} and all(t["reconciled"] for t in after)  # ...now imported ones
    by_id = {t["id"]: t for t in after}
    assert by_id[mine["id"]]["description"] == "Sirop" and by_id[mine["id"]]["state"] == "confirmed"
    # the statement's date (the day of the purchase) and text; each line backs the entry with its own text
    card = next(t for t in after if t["description"].startswith("Debit card payment // Coop"))
    assert card["date"] == "2026-01-04" and by_id[card["id"]]["counterparty"] == "Coop-1234 Exemple"
    acc = next(a for a in client.get("/api/reports/checks").json()["accounts"] if a["account_id"] == bank)
    assert acc["unbacked_count"] == 0 and Decimal(str(acc["balance"]["difference"])) == 0
    # and the feed goes on without repeating them
    assert sync(client, fid)["counts"] == {"booked": 24} and len(entries(client)) == 24


def test_only_what_no_statement_has_is_entered(client, accounts, fake):
    first = [f for f in camt_files() if f[1][0] <= "2026-01-09.xml"]
    client.post("/api/imports", files=first, data={"iban_map": MAP})
    n = len(entries(client))
    fid = connect(client, accounts)
    # a line the statement of that day does not have is not the account's; its last day may be incomplete
    fake.listed = [*as_listed(), ("2026-01-07", "-77.70", "Ailleurs"), ("2026-01-09", "-3.30", "Tard le soir")]
    f = sync(client, fid)
    assert f["counts"] == {"statement": n, "booked": 6 + 1, "skipped": 1}
    assert [(s["label"], s["note"]) for s in f["skipped"]] == [("Ailleurs", "not_on_statement")]
    assert len(entries(client)) == n + 7


def test_equal_payments_and_typed_ones_are_counted_right(client, accounts, fake):
    bank = accounts["1020"]["id"]
    typed = client.post("/api/quick", json={"text": "4.20 café", "account_id": bank}).json()["id"]
    day = str(dt.date.today())
    fid = connect(client, accounts)
    fake.listed = [(day, "-4.20", "Cafe Exemple"), (day, "-4.20", "Cafe Exemple"), (day, "-9.00", "Hors CHF", "EUR")]
    f = sync(client, fid)
    assert f["counts"] == {"linked": 1, "booked": 1, "skipped": 1}  # typed once, paid twice
    assert next(i for i in f["items"] if i["status"] == "linked")["transaction_id"] == typed
    # a third one comes, and the service rewords another: one new entry
    fake.listed = [(day, "-4.20", "Cafe Exemple"), (day, "-4.20", "CAFE EXEMPLE SA"), (day, "-4.20", "Cafe Exemple")]
    assert sync(client, fid)["counts"]["booked"] == 2
    # an entry the user deletes does not come back
    gone = next(i for i in f["items"] if i["status"] == "booked")["transaction_id"]
    assert client.delete(f"/api/transactions/{gone}").status_code == 200
    n = len(entries(client))
    sync(client, fid)
    assert len(entries(client)) == n


def test_the_same_amount_every_week(client, accounts, fake):
    """An entry typed for this week's payment is not taken for last week's, and an import follows the feed's links."""
    bank = accounts["1020"]["id"]

    def typed(date):
        return client.post("/api/transactions", json={"date": date, "description": "Cours", "lines": [
            {"account_id": bank, "amount": "-20"}, {"account_id": accounts["4100"]["id"], "amount": "20"}]}).json()["id"]

    second = typed("2026-01-12")
    fid = connect(client, accounts)
    fake.listed = [("2026-01-07", "-20.00", "Ecole"), ("2026-01-14", "-20.00", "Ecole")]
    f = sync(client, fid)
    assert {i["date"]: i["status"] for i in f["items"]} == {"2026-01-07": "booked", "2026-01-14": "linked"}
    assert next(i for i in f["items"] if i["status"] == "linked")["transaction_id"] == second
    # value dates far from the booking dates: the links decide, no line is left without its entry
    csv = b"Date;Valeur;Texte;Montant\n07.01.2026;01.01.2026;Ecole;-20.00\n14.01.2026;03.01.2026;Ecole;-20.00\n"
    m = {"delimiter": ";", "date_column": "Date", "value_date_column": "Valeur", "date_format": "%d.%m.%Y",
         "description_columns": ["Texte"], "amount_column": "Montant"}
    r = client.post("/api/imports", files={"files": ("x.csv", csv)}, data={"account_id": bank, "mapping": json.dumps(m)})
    assert r.json()["results"][0]["matched"] == 2, r.text
    assert len(entries(client)) == 2 and all(t["reconciled"] for t in entries(client))


def test_the_bill_a_feed_pays_is_settled_once(client, accounts, fake):
    inv = client.post("/api/invoices", json={"issuer": "Telecom Exemple", "amount": "64.35", "issue_date": "2026-01-02",
                                             "account_id": accounts["4300"]["id"]}).json()
    fid = connect(client, accounts)
    fake.listed = as_listed("07")
    sync(client, fid)
    assert client.get(f"/api/invoices/{inv['id']}").json()["status"] == "paid"
    client.patch(f"/api/accounts/{accounts['1020']['id']}", json={"iban": IBAN})
    client.post("/api/imports", files=camt_files())
    inv = client.get(f"/api/invoices/{inv['id']}").json()
    assert inv["status"] == "paid" and len(inv["payments"]) == 1


def test_failures_are_shown_and_tried_again(client, accounts, fake):
    fid = connect(client, accounts, every_hours=24)
    now = dt.datetime.now(dt.UTC)
    due = lambda f: dt.datetime.fromisoformat(f["next_sync_at"]) - now  # noqa: E731
    fake.down = True
    f = sync(client, fid)
    assert f["error"] == "down" and dt.timedelta(minutes=50) < due(f) < dt.timedelta(minutes=70)
    fake.down, fake.error = False, "access lost"  # the service answers, but lost the bank
    f = sync(client, fid)
    assert f["error"] == "access lost" and due(f) > dt.timedelta(hours=23)
    assert client.post(f"/api/feeds/{fid}/sync").json()["syncing"]
    fake.error = None
    assert sync(client, fid)["error"] is None
    client.patch(f"/api/feeds/{fid}", json={"enabled": False})
    assert client.post(f"/api/feeds/{fid}/sync").status_code == 409


def test_setup_checks_the_key_and_never_shows_it(client, accounts, fake):
    good = {"kind": "magicheidi", "secret": "good-key"}
    assert client.post("/api/feeds/connections", json={**good, "secret": "wrong-key"}).status_code == 422
    assert client.post("/api/feeds/connections", json={**good, "kind": "other"}).status_code == 422
    c = client.post("/api/feeds/connections", json=good).json()
    assert c[0]["accounts"][0]["iban"] == IBAN
    link = {**good, "remote_id": "c1"}
    assert client.post("/api/feeds", json={**link, "account_id": accounts["4100"]["id"]}).status_code == 422
    fid = connect(client, accounts)
    assert client.post("/api/feeds", json={**link, "account_id": accounts["1020"]["id"]}).status_code == 409
    assert "good-key" not in client.get("/api/feeds").text
    with SessionLocal() as db:
        secret = db.get(Feed, fid).secret
    assert "good-key" not in secret and vault.unseal(secret) == "good-key"
    assert client.patch(f"/api/feeds/{fid}", json={"secret": "wrong-key"}).status_code == 422
    assert client.delete(f"/api/feeds/{fid}").status_code == 200 and client.get("/api/feeds").json()["feeds"] == []


def test_magic_heidi_answers(monkeypatch):
    sent = []

    def get(url, headers, timeout):
        sent.append(url)
        if headers["Authorization"] != "Bearer k":
            return httpx.Response(401, json={"success": False, "error": "no", "code": "unauthorized"})
        if url.endswith("/bank/connections"):
            data = [{"id": "a/b", "providerName": "Banque", "status": "active", "lastSyncedAt": "2026-07-17T16:06:12+02:00",
                     "accounts": [{"id": "1", "iban": IBAN, "currency": "CHF", "designation": "Courant"}]},
                    {"id": "2", "status": "error"}]
            return httpx.Response(200, json={"success": True, "data": data})
        return httpx.Response(200, text='{"success":true,"data":{"truncated":false,"items":['
                              '{"date":"2026-07-01","amount":0.1,"currency":"CHF","isCredit":false,"label":"A  B","outcome":"not_booked"},'
                              '{"date":"2026-07-02","amount":1200,"currency":"CHF","isCredit":true,"label":"C","outcome":"x"}]}}')

    monkeypatch.setattr(magicheidi.httpx, "get", get)
    mh = magicheidi.MagicHeidi()
    ok, lost = mh.connections("k")
    assert ok.error is None and ok.accounts[0].iban == IBAN and ok.as_of.day == 17 and lost.error
    assert mh.transactions("k", "a/b") == [
        RemoteTransaction(dt.date(2026, 7, 1), D("-0.1"), "CHF", "A B"),
        RemoteTransaction(dt.date(2026, 7, 2), D("1200"), "CHF", "C")]
    assert sent[-1].endswith("/bank/connections/a%2Fb/entries")
    with pytest.raises(IntegrationError, match="refused"):
        mh.connections("other")
