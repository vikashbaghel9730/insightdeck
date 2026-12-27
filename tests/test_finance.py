"""Checks for the six financial tools. Expected values are worked out by hand."""
from conftest import ROOT

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import finance
from backend.finance import Inputs
from backend.main import app

client = TestClient(app)


def frame(**columns):
    n = len(next(iter(columns.values())))
    return pd.DataFrame({"date": pd.date_range("2024-01-01", periods=n, freq="MS"), **columns})


def run(df, name, **inputs):
    return finance.TOOLS[name](df, finance.find_columns(df), Inputs(**inputs))


def test_columns_are_found_by_name():
    df = frame(budget_revenue=[1, 2], cost_of_sales=[1, 2], actual_revenue=[3, 4], operating_expenses=[1, 1],
               net_income=[1, 1], cash_in=[1, 1], cash_out=[1, 1], unit_cost=[1, 1])
    assert finance.find_columns(df) == {
        "date": "date", "revenue": "actual_revenue", "cogs": "cost_of_sales", "opex": "operating_expenses",
        "profit": "net_income", "inflow": "cash_in", "outflow": "cash_out", "budget": "budget_revenue",
        "actual": "actual_revenue"}
    assert finance.default_agg("operating_expenses") == "sum" and finance.default_agg("rating") == "mean"
    assert finance.find_columns(df, {"cogs": "unit_cost"})["cogs"] == "unit_cost"
    for bad in ({"cogs": "nope"}, {"other": "date"}, {"date": "unit_cost"}, {"cogs": "date"}):
        with pytest.raises(ValueError):
            finance.find_columns(df, bad)


def test_profit_and_loss():
    r = run(frame(revenue=[100, 200], cogs=[40, 90], opex=[30, 50]), "pnl")
    assert [(m["gross_profit"], m["net_profit"]) for m in r["monthly"]] == [(60, 30), (110, 60)]
    assert r["cumulative"][1]["net_profit"] == r["totals"]["net_profit"] == 90
    assert r["cumulative"][1]["cogs"] == 130 and not r["notes"]


def test_profit_and_loss_with_missing_columns():
    r = run(frame(revenue=[100], profit=[30]), "pnl")
    assert r["totals"] == {"revenue": 100, "total_costs": 70, "net_profit": 30} and r["notes"]
    r = run(frame(revenue=[100], cogs=[40], profit=[25]), "pnl")
    assert r["totals"]["opex"] == 35
    r = run(frame(revenue=[100], opex=[40], profit=[25]), "pnl")
    assert r["totals"]["cogs"] == 35 and r["totals"]["gross_profit"] == 65
    r = run(frame(revenue=[100], cogs=[40]), "pnl")
    assert "net_profit" not in r["totals"] and r["totals"]["gross_profit"] == 60
    r = run(frame(revenue=[100], cogs=[-40], opex=[-10]), "pnl")  # costs stored as negative numbers
    assert r["totals"]["net_profit"] == 50
    for df in (frame(revenue=[100]), frame(revenue=[100], opex=[5]), pd.DataFrame({"revenue": [1], "cogs": [1]})):
        with pytest.raises(ValueError):
            run(df, "pnl")


def test_months_without_rows_count_as_zero():
    df = frame(revenue=[100, 50, 80], profit=[10, 5, 8]).drop(index=1)
    assert [m["revenue"] for m in run(df, "pnl")["monthly"]] == [100, 0, 80]


def test_cash_flow():
    r = run(frame(inflow=[100, 50, 80], outflow=[60, 120, 30]), "cash", opening_balance=20)
    assert [m["net"] for m in r["rows"]] == [40, -70, 50]
    assert [m["balance"] for m in r["rows"]] == [60, -10, 40] and r["ending_balance"] == 40
    assert any("Feb 2024" in n for n in r["notes"])
    r = run(frame(revenue=[100, 200], profit=[10, -20]), "cash")
    assert r["totals"] == {"inflow": 300, "outflow": 310, "net": -10} and "estimate" in r["notes"][0]
    with pytest.raises(ValueError):
        run(frame(revenue=[100, 200]), "cash")


def test_break_even():
    df = frame(revenue=[1])
    r = run(df, "breakeven", fixed_costs=1000, variable_cost=6, price=10)
    assert (r["units"], r["quantity"], r["revenue"]) == (250, 250, 2500)
    middle = r["rows"][10]
    assert middle["quantity"] == 250 and middle["revenue"] == middle["total_cost"]
    r = run(df, "breakeven", fixed_costs=100, variable_cost=7, price=10)
    assert r["units"] == 34 and r["revenue"] == pytest.approx(1000 / 3)
    assert run(df, "breakeven", fixed_costs=0.3, variable_cost=0, price=0.1)["units"] == 3  # no float rounding up
    assert run(df, "breakeven", fixed_costs=0)["units"] == 0
    with pytest.raises(ValueError):
        run(df, "breakeven", variable_cost=10, price=10)


def test_budget_vs_actual():
    r = run(frame(budget=[100, 100, 0], actual=[120, 90, 10]), "budget")
    assert [m["variance_pct"] for m in r["rows"]] == [20, -10, None]
    assert [m["contribution_pct"] for m in r["rows"]] == [10, -5, 5] and r["variance_pct"] == 10
    r = run(pd.DataFrame({"team": ["A", "A", "B"], "budget": [50, 50, 100], "actual": [60, 50, 80]}), "budget")
    assert {m["group"]: m["variance"] for m in r["rows"]} == {"A": 10, "B": -20}
    for df in (frame(budget=[1]), frame(actual=[1]), frame(budget=[0], actual=[1])):
        with pytest.raises(ValueError):
            run(df, "budget")


def test_scenarios():
    r = run(frame(revenue=[5, 90, 100, 110]), "scenarios", growth=10)
    assert len(r["rows"]) == 6 and r["rows"][0]["month"].startswith("2024-05")
    assert [r["rows"][1][k] for k in ("optimistic", "base", "pessimistic")] == pytest.approx([145.2, 121, 96.8])


def test_dcf():
    df = frame(revenue=[1000] * 14, profit=[100] * 14)
    r = run(df, "dcf", discount=10, yearly_growth=0, terminal_growth=0)
    assert r["base_profit"] == 1200  # the last 12 months, not all 14
    assert r["rows"][0]["present_value"] == pytest.approx(1090.909, abs=0.001)
    assert r["five_year_value"] == pytest.approx(4548.944, abs=0.001)  # 1200 x annuity factor 3.790787
    assert r["total_value"] == pytest.approx(12_000)  # 1200 a year for ever at 10%
    r = run(df, "dcf", discount=10, yearly_growth=5)
    assert r["rows"][4]["cash_flow"] == pytest.approx(1200 * 1.05 ** 5)
    assert run(df.head(6), "dcf")["base_profit"] == 1200
    with pytest.raises(ValueError):
        run(df, "dcf", discount=5, terminal_growth=5)
    with pytest.raises(ValueError):
        run(frame(revenue=[1, 2]), "dcf")


def upload(df=None, name="sales.csv"):
    content = df.to_csv(index=False).encode() if df is not None else (ROOT / "sample_data" / name).read_bytes()
    return client.post("/upload", files={"file": (name, content)}).json()


def test_route_agrees_with_the_raw_file():
    url = f"/datasets/{upload()['id']}/finance"
    raw = pd.read_csv(ROOT / "sample_data" / "sales.csv")
    r = client.post(url, json={}).json()
    assert {n for n in finance.TOOLS if "error" in r[n]} == {"budget"}
    assert r["pnl"]["totals"]["net_profit"] == pytest.approx(raw["profit"].sum())
    assert r["cash"]["ending_balance"] == pytest.approx(raw["profit"].sum())
    north = client.post(url, json={"filters": {"values": {"region": ["North"]}}}).json()
    assert north["pnl"]["totals"]["revenue"] == pytest.approx(raw[raw["region"] == "North"]["revenue"].sum())
    none = client.post(url, json={"filters": {"values": {"region": ["Mars"]}}}).json()
    assert all("error" in none[n] for n in finance.TOOLS if n != "breakeven")
    assert client.post(url, json={"columns": {"cogs": "region"}}).status_code == 400
    assert client.post(url, json={"inputs": {"discount": 0}}).status_code == 422


FULL = frame(revenue=[100 + i for i in range(14)], cogs=[40] * 14, opex=[30] * 14, inflow=[90] * 14,
             outflow=[95] * 14, budget=[100] * 14, actual=[100 + i for i in range(14)])


@pytest.mark.parametrize("df,messages", [(FULL, 0), (None, 1), (FULL[["date", "revenue"]], 4)])
def test_dashboard_draws_the_financial_tabs(monkeypatch, df, messages):
    from streamlit.testing.v1 import AppTest
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    import common
    monkeypatch.setattr(common.httpx, "request",
                        lambda method, url, timeout=None, **kw: client.request(method, url[len(common.API):], **kw))
    ds = upload(df)
    page = AppTest.from_file(str(ROOT / "frontend" / "views" / "dashboard.py"), default_timeout=60)
    for key, value in {"ds": ds, "charts": ds["default_charts"], "filters": {"values": {}}}.items():
        page.session_state[key] = value
    page.run()
    assert not page.exception and not page.error
    tabs = page.tabs[-6:]
    assert [t.label for t in tabs] == ["P&L", "Cash Flow", "Break-even", "Budget vs Actual", "Scenarios",
                                       "DCF Valuation"]
    assert sum(len(t.info) for t in tabs) == messages
    page.number_input(key="fin_fixed_costs").set_value(1000.0)
    page.number_input(key="fin_price").set_value(70.0)
    page.slider(key="fin_growth").set_value(10.0).run()
    assert not page.exception and not page.error
    assert next(m.value for m in page.metric if m.label == "Break-even quantity") == "100 units"
    if not messages:
        page.radio(key="fin_pnl_period").set_value("Cumulative").run()
        assert not page.exception
