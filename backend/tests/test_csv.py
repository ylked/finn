from decimal import Decimal

from app.importers.csv_import import CsvMapping, parse, parse_report

M = CsvMapping(date_column="Date", date_format="%d.%m.%Y", amount_mode="debit_credit",
               debit_column="Debit", credit_column="Credit", description_columns=["Text"])


def amounts(csv: str) -> list[Decimal]:
    entries, errors = parse(csv.encode(), M, "CHF")
    assert not errors
    return [e.amount for e in entries]


def test_refund_in_debit_column_is_money_in():
    csv = "Date;Text;Debit;Credit\n01.10.2026;Wash;2.45;\n02.10.2026;Dry;6.75;\n15.10.2026;Refund;-6.75;\n16.10.2026;Top-up;;20.00\n"
    assert amounts(csv) == [Decimal("-2.45"), Decimal("-6.75"), Decimal("6.75"), Decimal("20.00")]


def test_bank_writing_debits_as_negative_numbers():
    csv = "Date;Text;Debit;Credit\n01.10.2026;Shop;-12.00;\n02.10.2026;Shop;-3.50;\n03.10.2026;Salary;;100.00\n"
    assert amounts(csv) == [Decimal("-12.00"), Decimal("-3.50"), Decimal("100.00")]


def test_transfer_between_two_imported_accounts_is_merged(client, accounts):
    """Card charge classified as a top-up of a prepaid card that has its own statement: one transfer."""
    import json

    card = accounts["2051"]["id"]
    pre = client.post("/api/accounts", json={"code": "1215", "name": "Laundry card", "type": "asset"}).json()["id"]
    card_map = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y",
                "description_columns": ["Text"], "amount_column": "Amount", "invert_sign": True}
    pre_map = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y", "description_columns": ["Text"],
               "amount_mode": "debit_credit", "debit_column": "Debit", "credit_column": "Credit"}
    pre_csv = b"Date;Text;Debit;Credit\n02.03.2026;Recharge;;20.00\n06.03.2026;Recharge;;20.00\n04.03.2026;Wash;2.50;\n"
    card_csv = b"Date;Text;Amount\n01.03.2026;LAUNDRY TOPUP;20.00\n06.03.2026;LAUNDRY TOPUP;20.00\n"
    # the prepaid statement first: its top-ups are new entries waiting for a category
    r = client.post("/api/imports", files={"files": ("pre.csv", pre_csv)},
                    data={"account_id": pre, "mapping": json.dumps(pre_map)}).json()["results"][0]
    assert r["new"] == 3
    r = client.post("/api/imports", files={"files": ("card.csv", card_csv)},
                    data={"account_id": card, "mapping": json.dumps(card_map)}).json()["results"][0]
    assert r["new"] == 2

    # classifying the card charges as top-ups: the editor merges the 1st, the bulk move the 2nd
    topups = sorted(client.get("/api/transactions", params={"q": "TOPUP"}).json()["items"], key=lambda t: t["date"])
    t = client.get(f"/api/transactions/{topups[0]['id']}").json()
    body = {"date": t["date"], "description": t["description"], "counterparty": None, "notes": None, "confirm": True,
            "lines": [{"account_id": pre if ln["account_kind"] == "suspense" else ln["account_id"],
                       "amount": ln["amount"], "bank_entry_id": ln["bank_entry_id"]} for ln in t["lines"]]}
    t = client.put(f"/api/transactions/{t['id']}", json=body).json()
    assert all(ln["bank_entry_id"] for ln in t["lines"])  # both statement lines on one entry
    r = client.post("/api/transactions/bulk-account", json={"ids": [topups[1]["id"]], "account_id": pre}).json()
    assert r["merged"] == 1

    accs = {a["code"]: a for a in client.get("/api/accounts").json()}
    assert Decimal(accs["1215"]["balance"]) == Decimal("37.50")  # 2 x 20 in, 2.50 spent
    assert Decimal(accs["2051"]["balance"]) == Decimal("40.00")  # owed on the card
    assert len(client.get("/api/transactions", params={"account_id": pre}).json()["items"]) == 3


def test_manual_link_merges_the_other_half(client, accounts):
    """The other half was guessed wrong (confirmed), so it is not merged automatically: link it by hand."""
    import json

    bank = accounts["1020"]["id"]
    pre = client.post("/api/accounts", json={"code": "1216", "name": "Prepaid", "type": "asset", "kind": "cash"}).json()["id"]
    pre_map = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y", "description_columns": ["Text"],
               "amount_mode": "debit_credit", "debit_column": "Debit", "credit_column": "Credit"}
    client.post("/api/imports", files={"files": ("p.csv", b"Date;Text;Debit;Credit\n16.02.2026;Top-up;;20.00\n")},
                data={"account_id": pre, "mapping": json.dumps(pre_map)})
    half = client.get("/api/transactions", params={"account_id": pre}).json()["items"][0]
    client.post("/api/transactions/bulk-account", json={"ids": [half["id"]], "account_id": accounts["2051"]["id"]})
    # the bank side, entered by hand and put on the prepaid account
    tx = client.post("/api/transactions", json={"date": "2026-02-16", "description": "Debit card EEPROPERTY", "lines": [
        {"account_id": bank, "amount": "-20"}, {"account_id": pre, "amount": "20"}]}).json()
    cands = client.get(f"/api/transactions/{tx['id']}/match-candidates").json()
    c = next(x for x in cands if x["account_code"] == "1216")
    e = c["entries"][0]
    assert e["merge_with"]["id"] == half["id"]
    r = client.post(f"/api/bank-entries/{e['id']}/link/{c['line_id']}")
    assert r.status_code == 200
    assert client.get(f"/api/transactions/{half['id']}").status_code == 404
    accs = {a["code"]: a for a in client.get("/api/accounts").json()}
    assert Decimal(accs["1216"]["balance"]) == 20 and Decimal(accs["2051"]["balance"]) == 0


CARD = (b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n"
        b"1;18.11.2026;SHOP;15.63;;19.11.2026\n"
        b"1;;PAIEMENT MERCI;;500.00;20.11.2026\n"
        b"1;17.11.2026;CAFE;4.00;;19.11.2026\n")
CARD_MAP = {"delimiter": ";", "date_column": "Date d'achat", "date_format": "%d.%m.%Y", "description_columns": ["Texte"],
            "amount_mode": "debit_credit", "debit_column": "Debit", "credit_column": "Credit"}


def test_card_payment_without_purchase_date_uses_booking_date():
    entries, errors = parse(CARD, CsvMapping(**CARD_MAP), "CHF")
    assert not errors
    pay = next(e for e in entries if e.description == "PAIEMENT MERCI")
    assert pay.amount == Decimal("500.00") and str(pay.booking_date) == "2026-11-20"


def test_reimport_adds_only_rows_missed_before(client, accounts, monkeypatch):
    import json

    from app.importers import csv_import

    card = accounts["2051"]["id"]
    monkeypatch.setattr(csv_import, "_fallback_date_column", lambda *a: None)  # the importer before the fix
    r = client.post("/api/imports", files={"files": ("c.csv", CARD)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    assert r.json()["results"][0]["new"] == 2
    monkeypatch.undo()
    r = client.post("/api/imports", files={"files": ("c.csv", CARD)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    res = r.json()["results"][0]
    assert res["status"] == "ok" and res["new"] == 1 and res["duplicates"] == 2
    assert res["rows"] == res["new"] + res["duplicates"] + res["zero"] + res["ignored"] + len(res["errors"])
    r = client.post("/api/imports", files={"files": ("c.csv", CARD)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    assert r.json()["results"][0]["status"] == "duplicate"
    assert len(client.get("/api/imports").json()) == 1


def test_row_with_amount_but_no_date_is_reported_not_dropped():
    data = (b"Date;Texte;Debit;Credit\n"
            b"18.11.2026;SHOP;15.63;\n"
            b";MYSTERY;;500.00\n"
            b";;;\n")
    m = CsvMapping(**{**CARD_MAP, "date_column": "Date"})
    entries, errors = parse(data, m, "CHF")
    assert len(entries) == 1
    assert len(errors) == 1 and "no date" in errors[0]


def test_totals_row_checks_the_file_instead_of_being_reported():
    """Viseca ends with "Total des écritures de carte": it proves every row was read, or says what is missing."""
    head = b"Date;Texte;Debit;Credit\n18.11.2026;SHOP;15.63;\n19.11.2026;TRANSFERT;;100.00\n"
    m = CsvMapping(**{**CARD_MAP, "date_column": "Date"})
    r = parse_report(head + b";Total des \xe9critures de carte;15.63;100.00\n", m, "CHF")
    assert not r.errors and len(r.entries) == 2 and r.ignored == 1 and r.rows == 3
    r = parse_report(head + b";Total des \xe9critures de carte;35.63;100.00\n", m, "CHF")  # a 20.00 row not read
    assert len(r.errors) == 1 and "Line 4" in r.errors[0] and "64.37" in r.errors[0] and "84.37" in r.errors[0]


def test_new_export_read_with_other_settings_does_not_duplicate(client, accounts):
    """The first import took the text as description; a later export, read without description,
    adds only its new row (recognised by the identical raw rows), not the whole file again."""
    import json

    card = accounts["2051"]["id"]
    first = CARD.replace(b"1;;PAIEMENT MERCI;;500.00;20.11.2026\n", b"")
    client.post("/api/imports", files={"files": ("a.csv", first)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    later = CARD + b"1;21.11.2026;BAKERY;3.00;;22.11.2026\n"
    r = client.post("/api/imports", files={"files": ("b.csv", later)},
                    data={"account_id": card, "mapping": json.dumps({**CARD_MAP, "description_columns": []})}).json()["results"][0]
    assert r["new"] == 2 and r["duplicates"] == 2, r


def test_imported_files_are_kept(client, accounts):
    import json
    from pathlib import Path

    from app.config import get_settings
    from app.books.statement import sha256

    client.post("/api/imports", files={"files": ("c.csv", CARD)}, data={"account_id": accounts["2051"]["id"], "mapping": json.dumps(CARD_MAP)})
    kept = Path(get_settings().upload_dir) / "1" / "imports" / (sha256(CARD) + ".csv")
    assert kept.read_bytes() == CARD
    batch = client.get("/api/imports").json()[0]["id"]
    assert client.get(f"/api/imports/{batch}/entries").json()["has_file"] is True
    r = client.get(f"/api/imports/{batch}/file")
    assert r.status_code == 200 and r.content == CARD and "c.csv" in r.headers["content-disposition"]


def test_every_row_of_a_file_is_accounted_for(client, accounts):
    """rows read = imported + already known + zero + ignored (no date, no amount) + reported."""
    import json

    data = (b"Date;Text;Amount\n"
            b"02.01.2026;Coffee;-4.50\n"
            b"03.01.2026;Fee waived;0\n"
            b"04.01.2026;Pending;\n"  # a date but no amount: reported
            b";Total;\n"  # neither: ignored
            b";Orphan;-9.00\n"  # an amount but no date: reported
            b"05.01.2026;Book;-20.00\n")
    m = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y", "description_columns": ["Text"],
         "amount_mode": "single", "amount_column": "Amount"}
    r = client.post("/api/imports", files={"files": ("a.csv", data)},
                    data={"account_id": accounts["1020"]["id"], "mapping": json.dumps(m)}).json()["results"][0]
    assert r["rows"] == 6 and r["new"] == 2 and r["zero"] == 1 and r["ignored"] == 1 and len(r["errors"]) == 2, r
    assert r["rows"] == r["new"] + r["duplicates"] + r["zero"] + r["ignored"] + len(r["errors"])


BAL_MAP = {"delimiter": ";", "date_column": "Date", "date_format": "%d.%m.%Y", "description_columns": ["Text"],
           "amount_mode": "single", "amount_column": "Amount", "balance_column": "Balance"}


def _report(data: bytes, **kw):
    from app.importers.csv_import import parse_report

    return parse_report(data, CsvMapping(**{**BAL_MAP, **kw}), "CHF")


def test_balance_column_gives_opening_and_closing_oldest_or_newest_first():
    rows = [b"02.01.2026;Coffee;-4.50;95.50", b"03.01.2026;Salary;100.00;195.50", b"05.01.2026;Book;-20.00;175.50"]
    for body in (rows, rows[::-1]):
        r = _report(b"Date;Text;Amount;Balance\n" + b"\n".join(body) + b"\n")
        assert not r.errors and r.opening_balance == Decimal("100.00") and r.closing_balance == Decimal("175.50")


def test_card_balance_written_as_debt():
    # purchases as positive debits, the balance as what is owed: seen from the holder, -owed
    data = b"Date;Text;Amount;Balance\n01.02.2026;Shop;30.00;130.00\n02.02.2026;Payment;-100.00;30.00\n"
    r = _report(data, invert_sign=True)
    assert not r.errors and r.opening_balance == Decimal("-100.00") and r.closing_balance == Decimal("-30.00")


def test_balance_column_reveals_a_missing_row():
    data = (b"Date;Text;Amount;Balance\n02.01.2026;Coffee;-4.50;95.50\n"
            b"04.01.2026;Book;-20.00;55.50\n")  # 20.00 out on the 3rd is not in the file
    r = _report(data)
    assert len(r.errors) == 1 and "-20.00" in r.errors[0] and "Line 3" in r.errors[0]
    assert r.opening_balance == Decimal("100.00") and r.closing_balance == Decimal("55.50")


def test_csv_balances_are_checked_against_the_books(client, accounts):
    import json

    card = accounts["2051"]["id"]
    data = b"Date;Text;Amount;Balance\n01.02.2026;Shop;30.00;30.00\n02.02.2026;Cafe;5.00;35.00\n"
    r = client.post("/api/imports", files={"files": ("c.csv", data)},
                    data={"account_id": card, "mapping": json.dumps({**BAL_MAP, "invert_sign": True})}).json()["results"][0]
    assert r["status"] == "ok" and not r["errors"]
    b = client.get("/api/imports").json()[0]
    assert Decimal(b["opening_balance"]) == 0 and Decimal(b["closing_balance"]) == Decimal("35.00")  # owed
    a = next(x for x in client.get("/api/reports/checks").json()["accounts"] if x["account_id"] == card)
    assert a["balance"] and Decimal(a["balance"]["difference"]) == 0 and a["balance"]["lines_complete"]

    # the same file read again with the balance column once it was configured: balances filled
    other = b"Date;Text;Amount;Balance\n03.02.2026;Shop;10.00;45.00\n"
    client.post("/api/imports", files={"files": ("d.csv", other)},
                data={"account_id": card, "mapping": json.dumps({**BAL_MAP, "invert_sign": True, "balance_column": None})})
    r = client.post("/api/imports", files={"files": ("d.csv", other)},
                    data={"account_id": card, "mapping": json.dumps({**BAL_MAP, "invert_sign": True})}).json()["results"][0]
    assert r["status"] == "ok" and r["new"] == 0
    assert Decimal(client.get("/api/imports").json()[0]["closing_balance"]) == Decimal("45.00")


def test_same_purchase_in_two_exports_with_amounts_written_differently(client, accounts):
    """The year's transactions export writes 19.5, the monthly invoice 19.50 (and the card number
    differently): one purchase, imported once."""
    import json

    card = accounts["2051"]["id"]
    export = (b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n"
              b"5170 71XX;11.11.2026;APPLE.COM/BILL;19.5;;12.11.2026\n5170 71XX;13.11.2026;APPLE.COM/BILL;3.0;;16.11.2026\n")
    invoice = (b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n"
               b"517071XX;11.11.2026;APPLE.COM/BILL;19.50;;12.11.2026\n517071XX;13.11.2026;APPLE.COM/BILL;3.00;;16.11.2026\n"
               b"517071XX;20.11.2026;TODOIST;7.00;;21.11.2026\n")
    client.post("/api/imports", files={"files": ("transactions.csv", export)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    r = client.post("/api/imports", files={"files": ("invoice.csv", invoice)},
                    data={"account_id": card, "mapping": json.dumps(CARD_MAP)}).json()["results"][0]
    assert r["new"] == 1 and r["duplicates"] == 2, r


def test_balance_carried_forward_gives_the_statement_balances(client, accounts):
    """A card invoice starts with the balance carried from the last one ("Report de solde", no date):
    the opening balance; the closing follows from the rows, so the books can be checked against it."""
    import json

    card = accounts["2051"]["id"]
    data = (b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n"
            b";;Report de solde;348.1;;\n"
            b"1;03.12.2026;VOTRE PAIEMENT QR;;348.10;04.12.2026\n"
            b"1;08.12.2026;TODOIST;7.00;;09.12.2026\n")
    rep = csv_import_report(data)
    assert not rep.errors and rep.ignored == 1 and len(rep.entries) == 2
    assert rep.opening_balance == Decimal("-348.10") and rep.closing_balance == Decimal("-7.00")  # owed
    r = client.post("/api/imports", files={"files": ("invoice.csv", data)},
                    data={"account_id": card, "mapping": json.dumps(CARD_MAP)}).json()["results"][0]
    assert r["status"] == "ok" and not r["errors"]
    b = client.get("/api/imports").json()[0]
    assert Decimal(b["opening_balance"]) == Decimal("348.10") and Decimal(b["closing_balance"]) == Decimal("7.00")
    # the books lack what was owed before it (no earlier statement): its own lines are complete, the
    # difference comes from before
    assert b["balance_ok"] is False and b["period_ok"] is True and Decimal(b["carried_difference"]) == Decimal("348.10")
    # what was owed before is booked (the last bill, paid from the bank): the books now agree with it
    _entry = client.post("/api/transactions", json={"date": "2026-11-30", "description": "Achats précédents", "lines": [
        {"account_id": card, "amount": "-348.10"}, {"account_id": accounts["4100"]["id"], "amount": "348.10"}]})
    assert _entry.status_code == 200, _entry.text
    assert client.get("/api/imports").json()[0]["balance_ok"] is True


def csv_import_report(data: bytes):
    from app.importers.csv_import import parse_report

    return parse_report(data, CsvMapping(**CARD_MAP), "CHF", debt=True)


def test_invoice_adds_up_with_lines_known_from_an_earlier_export(client, accounts):
    """The year's export brought two purchases; the invoice lists them again (skipped as known) with one
    new: the invoice still adds up (the integrity check runs after the test)."""
    import json

    card = accounts["2051"]["id"]
    export = b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n1;11.11.2026;APPLE;19.5;;12.11.2026\n1;13.11.2026;COOP;3.0;;16.11.2026\n"
    invoice = (b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n;;Report de solde;10.00;;\n"
               b"1;11.11.2026;APPLE;19.50;;12.11.2026\n1;13.11.2026;COOP;3.00;;16.11.2026\n1;20.11.2026;TODOIST;7.00;;21.11.2026\n")
    client.post("/api/imports", files={"files": ("t.csv", export)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    r = client.post("/api/imports", files={"files": ("i.csv", invoice)},
                    data={"account_id": card, "mapping": json.dumps(CARD_MAP)}).json()["results"][0]
    assert r["new"] == 1 and r["duplicates"] == 2
    b = client.get("/api/imports").json()[0]
    assert Decimal(b["opening_balance"]) == 10 and Decimal(b["closing_balance"]) == Decimal("39.50")


def test_reread_with_a_corrected_profile_changes_only_dates(client, accounts):
    """Imported with the purchase date as the booking date; read again with the bank's booking date
    ("Ecriture") and the purchase date as value date: dates move, entries stay dated by purchase, and the
    next export read with the corrected profile is recognised."""
    import json

    card = accounts["2051"]["id"]
    wrong = {**CARD_MAP, "date_column": "Date d'achat"}
    right = {**CARD_MAP, "date_column": "Ecriture", "value_date_column": "Date d'achat"}
    pid = client.post("/api/csv-profiles", json={"name": "Card", "config": right}).json()["id"]
    data = b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n1;31.12.2025;MONTA;5.60;;02.01.2026\n1;03.01.2026;COOP;8.00;;05.01.2026\n"
    client.post("/api/imports", files={"files": ("t.csv", data)}, data={"account_id": card, "mapping": json.dumps(wrong)})
    batch = client.get("/api/imports").json()[0]["id"]
    # a mapping that would change amounts is refused, nothing changes
    bad = client.post(f"/api/imports/{batch}/reread", json={"mapping": json.dumps({**right, "debit_column": "Credit", "credit_column": "Debit"})})
    assert bad.status_code == 422
    r = client.post(f"/api/imports/{batch}/reread", json={"profile_id": pid})
    assert r.status_code == 200, r.text
    assert r.json()["redated"] == 2
    lines = client.get(f"/api/imports/{batch}/entries").json()
    assert [e["date"] for e in lines["entries"]] == ["2026-01-02", "2026-01-05"] and lines["from_date"] == "2026-01-02"
    txs = client.get("/api/transactions", params={"account_id": card}).json()["items"]
    assert sorted(t["date"] for t in txs if t["source"] == "csv") == ["2025-12-31", "2026-01-03"]  # still by purchase
    # a file whose known lines live in another import keeps its whole period
    inv = b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n1;03.01.2026;COOP;8.00;;05.01.2026\n1;08.01.2026;SBB;4.00;;09.01.2026\n"
    client.post("/api/imports", files={"files": ("i.csv", inv)}, data={"account_id": card, "mapping": json.dumps(wrong)})
    ib = next(b for b in client.get("/api/imports").json() if b["filename"] == "i.csv")
    assert client.post(f"/api/imports/{ib['id']}/reread", json={"profile_id": pid}).status_code == 200
    ib = next(b for b in client.get("/api/imports").json() if b["filename"] == "i.csv")
    assert (ib["from_date"], ib["to_date"]) == ("2026-01-05", "2026-01-09")
    later = data + b"1;06.01.2026;MIGROS;12.00;;07.01.2026\n"
    r = client.post("/api/imports", files={"files": ("t2.csv", later)}, data={"account_id": card, "profile_id": str(pid)}).json()["results"][0]
    assert r["new"] == 1 and r["duplicates"] == 2, r


def test_card_lines_complete_with_payments_known_only_from_its_bills(client, accounts):
    """The card's exports have no bill payments (only its PDF bills do): a payment from the bank marked
    as on no statement still completes the card's lines, so the account shows no error."""
    import json

    card, bank = accounts["2051"]["id"], accounts["1020"]["id"]
    export = b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n1;01.10.2026;COOP;30.00;;02.10.2026\n1;08.11.2026;SBB;12.00;;09.11.2026\n"
    client.post("/api/imports", files={"files": ("t.csv", export)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    pay = client.post("/api/transactions", json={"date": "2026-11-05", "description": "Paiement facture carte", "lines": [
        {"account_id": bank, "amount": "-30"}, {"account_id": card, "amount": "30"}]}).json()
    client.put(f"/api/transactions/{pay['id']}/off-statement", json={"value": True})
    invoice = b"Card;Date d'achat;Texte;Debit;Credit;Ecriture\n;;Report de solde;12.00;;\n1;20.11.2026;TODOIST;7.00;;21.11.2026\n"
    client.post("/api/imports", files={"files": ("i.csv", invoice)}, data={"account_id": card, "mapping": json.dumps(CARD_MAP)})
    a = next(x for x in client.get("/api/reports/checks").json()["accounts"] if x["account_id"] == card)
    assert Decimal(a["balance"]["statement"]) == 19 and Decimal(a["balance"]["difference"]) == 0
    assert a["balance"]["lines_complete"] is True
