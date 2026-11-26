import pytest
from decimal import Decimal

from .test_accounting import camt_files


def test_ai_classification_and_review(client, accounts, monkeypatch):
    from app import worker as w
    from app.ai import classify
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "ai_base_url", "http://fake")
    monkeypatch.setattr(s, "ai_text_model", "fake-model")
    seen = []

    def fake_chat(model, messages):
        seen.append(messages)
        txt = messages[-1]["content"]
        if "UBER" in txt:
            return {"account_code": "4120", "confidence": 0.93, "reason": "Livraison Uber Eats"}
        return {"account_code": "9999", "confidence": 0.5, "reason": "?"}  # invalid -> error

    monkeypatch.setattr(classify, "chat_json", fake_chat)
    bank = accounts["1020"]["id"]
    client.patch(f"/api/accounts/{bank}", json={"iban": "CH690027427423101840J"})
    client.post("/api/imports", files=camt_files())
    from app.db import SessionLocal
    from app.models import Transaction
    from sqlalchemy import select

    with SessionLocal() as db:
        ids = db.scalars(select(Transaction.id).where(Transaction.ai_status == "pending")).all()
    for i in ids:
        w._classify_one(i)
    assert "Chart of accounts" in seen[0][-1]["content"]

    auto = client.get("/api/transactions", params={"state": "auto"}).json()
    assert auto["total"] >= 1
    assert all("Uber" in t["description"] or "UBER" in t["description"] for t in auto["items"])
    t = auto["items"][0]
    # no past classification behind it: the model's own confidence is capped
    assert t["ai_confidence"] == 0.8 and any(ln["account_code"] == "4120" for ln in t["lines"])
    # confirm in bulk
    r = client.post("/api/transactions/confirm", json=[x["id"] for x in auto["items"]]).json()
    assert r["confirmed"] == auto["total"]
    # failed ones stay unclassified and keep a reason
    left = client.get("/api/transactions", params={"state": "unclassified"}).json()["items"][0]
    assert "AI error" in (left["ai_reason"] or "")


def test_person_account_needs_the_name(client, accounts, monkeypatch):
    """The model may not put a payment on a person's account when that person is not named."""
    from app.ai import classify
    from app.config import get_settings
    from app.db import SessionLocal
    import datetime as dt

    from app.accounting import LineIn, create_transaction, suspense_account
    from app.ai.classify import classify_with_ai
    from app.models import Ledger, Transaction

    s = get_settings()
    monkeypatch.setattr(s, "ai_base_url", "http://fake")
    person = client.post("/api/accounts/persons", json={"name": "Mariem Baccari", "owed_to_me": True}).json()
    monkeypatch.setattr(classify, "chat_json", lambda model, messages: {
        "account_code": person["code"], "confidence": 0.95, "reason": "variante du nom"})
    with SessionLocal() as db:
        led = db.query(Ledger).one()
        bank, susp = accounts["1020"]["id"], suspense_account(db, led.id).id
        ids = []
        for text in ("Credit UBS TWINT // T Pesic", "Credit UBS TWINT // BACCARI, MARIEM"):
            tx = create_transaction(db, led.id, dt.date(2026, 3, 1), text,
                                    [LineIn(bank, Decimal("11")), LineIn(susp, Decimal("-11"))], source="manual", state="unclassified")
            db.flush()
            ids.append(tx.id)
        db.get(Transaction, ids[0]).counterparty = "Mariem Baccari"  # a guess written earlier must not count
        assert classify_with_ai(db, db.get(Transaction, ids[0])) is False
        t0 = db.get(Transaction, ids[0])
        assert t0.state == "unclassified" and "name not in the transaction" in t0.ai_reason
        assert classify_with_ai(db, db.get(Transaction, ids[1])) is True
        assert any(ln.account_id == person["id"] for ln in db.get(Transaction, ids[1]).lines)
        # the user's own surname is not a relative's name
        sister = client.post("/api/accounts/persons", json={"name": "Myriem Dekhli", "owed_to_me": True}).json()
        led.settings = {**(led.settings or {}), "owner_names": ["Dekhli Nima"]}
        monkeypatch.setattr(classify, "chat_json", lambda model, messages: {
            "account_code": sister["code"], "confidence": 0.9, "reason": "nom Dekhli"})
        pay = create_transaction(db, led.id, dt.date(2026, 3, 2), "Salaire EPFL Dekhli Nima",
                                 [LineIn(bank, Decimal("1217.80")), LineIn(susp, Decimal("-1217.80"))], source="manual", state="unclassified")
        db.flush()
        assert classify_with_ai(db, pay) is False
        # a document matched to incoming money is attached, without re-categorising it
        from app.ai.receipts import apply_receipt_to_transaction
        from app.models import Receipt
        r = Receipt(ledger_id=led.id, filename="payslip.pdf", storage_path="/dev/null", mime_type="application/pdf",
                    sha256="x", status="unmatched", kind="receipt",
                    extracted={"total": "1217.80", "splits": [{"account_code": sister["code"], "amount": "1217.80"}]})
        db.add(r)
        db.flush()
        assert apply_receipt_to_transaction(db, r, pay) is False
        assert r.transaction_id == pay.id and all(ln.account_id != sister["id"] for ln in pay.lines)
        db.rollback()
    from app.ai.classify import fold
    assert fold("Maëlys Bühler") == "maelys buehler"


def test_receipt_flow(client, accounts, monkeypatch):
    from app import worker as w
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "ai_base_url", "http://fake")
    monkeypatch.setattr(s, "ai_vision_model", "fake-vision")
    monkeypatch.setattr(w, "extract", lambda db, r: {
        "merchant": "Migros Dorigny", "date": "2026-01-07", "total": "28.10", "currency": "CHF",
        "splits": [{"account_code": "4100", "amount": "20.10", "label": "food"},
                   {"account_code": "4030", "amount": "8.00", "label": "detergent"}]})
    jpg = b"\xff\xd8\xff\xe0" + b"0" * 100
    # receipt uploaded BEFORE the bank statement is imported
    r = client.post("/api/receipts", files={"files": ("ticket.jpg", jpg, "image/jpeg")}).json()[0]
    assert r["status"] == "pending"
    w._receipt_one(r["id"])
    assert client.get(f"/api/receipts/{r['id']}").json()["status"] == "unmatched"

    bank = accounts["1020"]["id"]
    client.patch(f"/api/accounts/{bank}", json={"iban": "CH690027427423101840J"})
    client.post("/api/imports", files=camt_files())
    rr = client.get(f"/api/receipts/{r['id']}").json()
    assert rr["status"] == "matched"
    tx = client.get(f"/api/transactions/{rr['transaction_id']}").json()
    assert tx["state"] == "auto" and len(tx["lines"]) == 3
    assert {ln["account_code"] for ln in tx["lines"]} >= {"4100", "4030"}
    assert sum(Decimal(ln["amount"]) for ln in tx["lines"]) == 0


def test_pdf_rendering_is_thread_safe(tmp_path):
    """The worker renders receipts in parallel threads; PDFium itself is not thread-safe."""
    from concurrent.futures import ThreadPoolExecutor

    import pypdfium2 as pdfium

    from app.ai.receipts import file_to_images

    import pypdfium2.raw as raw

    paths = []
    for i in range(8):  # a few pages of text each: blank pages are too quick to collide
        doc = pdfium.PdfDocument.new()
        for _ in range(3):
            page = doc.new_page(600, 800)
            for k in range(40):
                obj = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", 12.0)
                raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 20, 20 + k * 18)
                raw.FPDFPage_InsertObject(page, obj)
            raw.FPDFPage_GenerateContent(page)
            page.close()
        p = tmp_path / f"r{i}.pdf"
        doc.save(str(p))
        doc.close()
        paths.append(p)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda p: file_to_images(p, "application/pdf"), paths * 10))
    assert all(len(r) == 3 for r in res)


@pytest.mark.books_allow("receipt_entry_without_receipt")  # the second entry is kept on purpose
def test_deleting_a_receipt_deletes_the_entry_it_created(client, accounts):
    jpg = b"\xff\xd8\xff\xe0" + b"1" * 100
    cash = accounts["1000"]["id"] if "1000" in accounts else accounts["1020"]["id"]

    def entry():
        r = client.post("/api/receipts", files={"files": ("t.jpg", jpg + bytes([len(client.get('/api/receipts').json())]), "image/jpeg")}).json()[0]
        client.patch(f"/api/receipts/{r['id']}", json={"merchant": "Kiosk", "date": "2026-03-02", "total": "4.50", "currency": "CHF"})
        tx = client.post(f"/api/receipts/{r['id']}/transaction", json={"payment_account_id": cash})
        assert tx.status_code == 200, tx.text
        return r["id"], tx.json()["id"]

    rid, txid = entry()
    res = client.delete(f"/api/receipts/{rid}").json()
    assert res["deleted_transaction"] == txid
    assert client.get(f"/api/transactions/{txid}").status_code == 404
    ev = [e for e in client.get("/api/history").json() if e["transaction_id"] == txid and e["action"] == "deleted"]
    assert len(ev) == 1 and ev[0]["can_undo"]

    rid, txid = entry()  # removed from inside the entry: the entry stays
    assert client.delete(f"/api/receipts/{rid}?keep_entry=true").json()["deleted_transaction"] is None
    assert client.get(f"/api/transactions/{txid}").status_code == 200
