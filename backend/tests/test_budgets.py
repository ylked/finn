"""Budgets: lines spread over time, validation, planned vs actual, forecasts, suggestions."""

import datetime as dt
from decimal import Decimal

import pytest

from app.budgets import plan
from app.budgets.plan import Span

D = Decimal
d = dt.date


# ---------------------------------------------------------------------------- spreading (pure)


def test_a_line_spreads_over_its_periods():
    monthly = Span(D(100), "month", d(2026, 1, 1), d(2026, 12, 31))
    assert plan.total(monthly) == 1200
    assert plan.planned(monthly, d(2026, 3, 1), d(2026, 3, 31)) == 100
    assert plan.planned(monthly, d(2026, 2, 1), d(2026, 2, 14)) == 50  # half of February's days
    # starting mid-month: that month gets its share only
    late = Span(D(310), "month", d(2026, 3, 16), d(2026, 4, 30))
    assert plan.planned(late, d(2026, 3, 1), d(2026, 3, 31)) == 160
    assert plan.total(late) == 160 + 310
    # once: the amount over the line's own range
    bill = Span(D(600), "once", d(2026, 3, 1), d(2026, 3, 31))
    assert plan.total(bill) == 600 and plan.planned(bill, d(2026, 1, 1), d(2026, 2, 28)) == 0
    assert plan.planned(bill, d(2026, 3, 1), d(2026, 3, 31)) == 600
    assert plan.total(Span(D(300), "quarter", d(2026, 1, 1), d(2026, 12, 31))) == 1200
    assert plan.total(Span(D(1000), "year", d(2026, 1, 1), d(2026, 6, 30))).quantize(D("0.01")) == D("495.89")
    assert plan.total(Span(D(70), "week", d(2026, 1, 5), d(2026, 1, 18))) == 140  # two Monday-Sunday weeks


def test_suggestions_take_the_usual_month_and_the_exceptions():
    history = {d(2025, m, 1): D(400) for m in range(12, 13)} | {d(2026, m, 1): D(400) for m in range(1, 12)}
    history[d(2026, 3, 1)] = D(1000)  # a yearly bill on top in March
    s = plan.suggest(history, d(2027, 1, 1), d(2027, 12, 31))
    assert [(x.frequency, x.amount, x.start, x.end) for x in s] == [
        ("month", 400, d(2027, 1, 1), d(2027, 12, 31)),
        ("once", 600, d(2027, 3, 1), d(2027, 3, 31)),
    ]
    assert plan.suggest({d(2026, 1, 1): D(0)}, d(2027, 1, 1), d(2027, 12, 31)) == []


# ---------------------------------------------------------------------------- API


def _budget(client, **kw):
    r = client.post("/api/budgets", json={"name": "2026", "start": "2026-01-01", "end": "2026-12-31", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _lines(client, bid, *lines, status=200):
    r = client.post(f"/api/budgets/{bid}/lines", json={"lines": list(lines)})
    assert r.status_code == status, r.text
    return r.json()


def _spend(client, accounts, date, amount, code="4100"):
    a = {k: v["id"] for k, v in accounts.items()}
    r = client.post("/api/transactions", json={"date": date, "description": "COOP", "lines": [
        {"account_id": a[code], "amount": str(amount)}, {"account_id": a["1020"], "amount": str(-amount)}]})
    assert r.status_code == 200, r.text


def test_lines_are_validated(client, accounts):
    a = {k: v["id"] for k, v in accounts.items()}
    b = _budget(client)
    line = {"account_id": a["4100"], "amount": "400", "frequency": "month", "start": "2026-01-01", "end": "2026-12-31"}
    # several lines on one account: a monthly amount and a one-off bill
    _lines(client, b["id"], line, {**line, "amount": "600", "frequency": "once", "start": "2026-03-01",
                                   "end": "2026-03-31", "label": "Assurance annuelle"})
    for bad in ({"account_id": a["41"]},  # its group: would count 4100 twice
                {"account_id": a["1020"]},  # not an expense or income account
                {"amount": "0"}, {"end": "2027-01-31"}, {"start": "2026-05-01", "end": "2026-04-01"}):
        _lines(client, b["id"], {**line, **bad}, status=422)
    # all or none
    _lines(client, b["id"], {**line, "account_id": a["4200"]}, {**line, "amount": "-1"}, status=422)
    assert client.get("/api/budgets").json()[0]["lines"] == 2
    # the period cannot shrink under its lines; an account used in a budget cannot be deleted
    assert client.patch(f"/api/budgets/{b['id']}", json={"end": "2026-06-30"}).status_code == 422
    assert client.delete(f"/api/accounts/{a['4100']}").status_code == 409
    lid = client.get(f"/api/budgets/{b['id']}").json()["expense"]["rows"][0]["lines"][1]["id"]
    r = client.patch(f"/api/budgets/{b['id']}/lines/{lid}", json={"amount": "650", "label": ""})
    assert r.status_code == 200 and D(r.json()["total"]) == 650 and r.json()["label"] is None
    assert client.delete(f"/api/budgets/{b['id']}/lines/{lid}").status_code == 200


def test_planned_vs_actual_with_forecast(client, accounts):
    from app.budgets import analysis
    from app.db import SessionLocal
    from app.models import Budget, Ledger

    a = {k: v["id"] for k, v in accounts.items()}
    b = _budget(client)
    _lines(client, b["id"],
           {"account_id": a["4100"], "amount": "400", "frequency": "month", "start": "2026-01-01", "end": "2026-12-31"},
           {"account_id": a["4100"], "amount": "600", "frequency": "once", "start": "2026-03-01", "end": "2026-03-31"},
           {"account_id": a["3000"], "amount": "5000", "frequency": "month", "start": "2026-01-01", "end": "2026-12-31"})
    # a year of history at 400 a month, then 2026: 450 a month and the March bill
    for m in range(1, 13):
        _spend(client, accounts, f"2025-{m:02d}-10", 400)
    for m in range(1, 7):
        _spend(client, accounts, f"2026-{m:02d}-10", 450 + (600 if m == 3 else 0))
    _spend(client, accounts, "2026-02-03", 80, code="4200")  # not planned

    with SessionLocal() as db:
        budget = db.get(Budget, b["id"])
        r = analysis.analyse(db, db.get(Ledger, budget.ledger_id), budget, today=d(2026, 6, 30))
    assert r["as_of"] == d(2026, 6, 30) and r["months"][0] == "2026-01"
    row = r["expense"]["rows"][0]
    assert row["account"]["code"] == "4100" and len(row["lines"]) == 2
    assert row["planned"] == D("5400.00") and row["planned_to_date"] == D("3000.00")  # 6 × 400 + 600
    assert row["actual"] == D("3300.00") and row["variance"] == D("300.00")
    assert row["last_year"] == D("2400.00")
    assert row["months"][2] == {"month": "2026-03", "planned": D("1000.00"), "actual": D("1050.00")}
    assert row["months"][6]["actual"] is None
    # history: the 12 months before June 2026, i.e. 7 × 400 in 2025, then 450 (1050 in March)
    st = row["stats"]
    assert st["months"] == 12 and st["active_months"] == 12 and st["median"] == D("400.00")
    assert st["mean"] == D("470.83")
    fc = row["forecast"]
    assert fc["low"] <= fc["expected"] <= fc["high"] and fc["run_rate"] > row["actual"]
    assert 0 <= fc["p_unfavourable"] <= 1 and row["status"] in ("ok", "watch", "risk")
    # planned income with nothing received: under the plan
    inc = r["income"]["rows"][0]
    assert inc["actual"] == 0 and inc["status"] == "risk" and inc["forecast"]["p_unfavourable"] == 1
    # outside the budget, in the total
    exp = r["expense"]
    assert [u["account"]["code"] for u in exp["unbudgeted"]] == ["4200"]
    assert exp["total"]["actual"] == D("3380.00") and exp["total"]["unbudgeted"] == D("80.00")
    # a finished budget, analysed later: the history still covers whole months (May 2026 included)
    old = _budget(client, name="2025", start="2025-01-01", end="2025-12-31")
    _lines(client, old["id"], {"account_id": a["4100"], "amount": "400", "frequency": "month", "start": "2025-01-01",
                               "end": "2025-12-31"})
    with SessionLocal() as db:
        budget = db.get(Budget, old["id"])
        o = analysis.analyse(db, db.get(Ledger, budget.ledger_id), budget, today=d(2026, 6, 30))
    assert o["as_of"] == d(2025, 12, 31) and o["expense"]["rows"][0]["actual"] == D("4800.00")
    assert o["expense"]["rows"][0]["stats"]["mean"] == D("470.83")
    assert o["expense"]["rows"][0]["forecast"]["expected"] == D("4800.00")  # nothing left to forecast
    cum = exp["cumulative"]
    assert cum[5]["actual"] == D("3380.00") and cum[11]["actual"] is None and cum[11]["planned"] == D("5400.00")
    assert cum[11]["expected"] >= cum[5]["actual"]
    # June is the current month: the forecast leaves from May's actual
    assert cum[4]["expected"] == cum[4]["low"] == cum[4]["actual"] and cum[3]["expected"] is None


def test_suggestions_and_copy(client, accounts):
    b = _budget(client, name="2027", start="2027-01-01", end="2027-12-31")
    today = dt.date.today()
    first = plan.month_start(today)
    for i in range(1, 13):
        m = plan.add_years(first, -1) + dt.timedelta(days=31 * (i - 1) + 5)
        _spend(client, accounts, m.isoformat(), 400 + (800 if i == 4 else 0))
    s = client.get(f"/api/budgets/{b['id']}/suggestions").json()
    kinds = {(x["account"]["code"], x["frequency"]) for x in s}
    assert ("4100", "month") in kinds and ("4100", "once") in kinds
    _lines(client, b["id"], *[{k: x[k] for k in ("frequency", "amount", "start", "end")} | {"account_id": x["account"]["id"]}
                              for x in s])
    assert client.get(f"/api/budgets/{b['id']}/suggestions").json() == []  # planned now
    c = client.post(f"/api/budgets/{b['id']}/copy", json={"name": "2028"}).json()
    assert c["start"] == "2028-01-01" and c["lines"] == len(s)
    assert client.delete(f"/api/budgets/{b['id']}").status_code == 200
    assert [x["name"] for x in client.get("/api/budgets").json()] == ["2028"]


@pytest.mark.parametrize("period", [("2026-01-01", "2025-12-31"), ("2026-01-01", "2032-01-01")])
def test_budget_period_is_checked(client, accounts, period):
    r = client.post("/api/budgets", json={"name": "x", "start": period[0], "end": period[1]})
    assert r.status_code == 422
