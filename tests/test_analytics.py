"""Checks for the eight analytics tools. Expected values are worked out by hand or by another method."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("APP_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import analytics  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def upload(name="sales_customers.csv"):
    r = client.post("/upload", files={"file": (name, (ROOT / "sample_data" / name).read_bytes())})
    assert r.status_code == 200, r.text
    return r.json()


def run(ds, **body):
    r = client.post(f"/datasets/{ds['id']}/analytics", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def monthly(values, start="2024-01-01"):
    """One row on the first of each month."""
    return pd.DataFrame({"date": pd.date_range(start, periods=len(values), freq="MS"),
                         "revenue": [float(v) for v in values]})


def tool(name, df):
    return analytics.TOOLS[name](df, analytics.find_columns(df))


def test_all_tools_work_on_customer_sample():
    result = run(upload())
    assert result["columns"] == {"date": "date", "revenue": "revenue", "customer": "customer_id",
                                 "order": "order_id", "product": "product", "channel": "channel"}
    for name in analytics.TOOLS:
        assert "error" not in result[name], (name, result[name])


def test_missing_customers_only_affects_tools_that_need_them():
    result = run(upload("sales.csv"))
    failed = {n for n in analytics.TOOLS if "error" in result[n]}
    assert failed == {"rfm", "cohort", "funnel"}
    assert "customer" in result["rfm"]["error"]


def test_kpis():
    df = pd.DataFrame({"date": pd.to_datetime(["2025-01-02", "2025-01-30", "2025-02-03", "2025-02-27"]),
                       "order_id": ["A", "A", "B", "C"], "product": ["Pen", "Book", "Book", "Pen"],
                       "revenue": [100, 100, 200, 50]})
    cards = {c["label"]: c["raw"] for c in tool("kpis", df)["cards"]}
    assert cards == {"Revenue": 450, "Orders": 3, "AOV": 150, "MoM Growth": 25, "Top Product": "Book"}


def test_unfinished_months_are_left_out():
    days = pd.to_datetime(["2025-01-20", "2025-02-01", "2025-02-28", "2025-03-31", "2025-04-10"])
    s, notes = analytics.monthly_revenue(pd.DataFrame({"date": days, "revenue": [1, 2, 3, 4, 5]}),
                                         {"date": "date", "revenue": "revenue"})
    assert [str(p) for p in s.index] == ["2025-02", "2025-03"] and list(s) == [5, 4] and len(notes) == 2


def test_trend_moving_average_and_yoy():
    rows = tool("trend", monthly([10, 20, 60, *[50] * 9, 15]))["rows"]
    assert [r["moving_avg"] for r in rows[:3]] == [None, None, 30]
    assert rows[11]["yoy"] is None and rows[12]["yoy"] == 50


def test_trend_counts_empty_months_as_zero():
    df = monthly([10, 20, 30]).drop(index=1)
    assert [r["revenue"] for r in tool("trend", df)["rows"]] == [10, 0, 30]


def test_rfm_scores():
    # Customer 5 is the newest, most frequent and biggest spender. Customer 1 is the opposite.
    rows = [(f"C{i}", pd.Timestamp("2025-01-01") + pd.Timedelta(days=i * 10), 100 * i)
            for i in range(1, 6) for _ in range(i)]
    r = tool("rfm", pd.DataFrame(rows, columns=["customer_id", "date", "revenue"]))
    got = {c["customer"]: (c["recency"], c["frequency"], c["monetary"], c["R"], c["F"], c["M"]) for c in r["rows"]}
    assert got["C5"] == (1, 5, 2500, 5, 5, 5) and got["C1"] == (41, 1, 100, 1, 1, 1)
    assert got["C3"][3:] == (3, 3, 3)
    assert {c["customer"]: c["segment"] for c in r["rows"]}["C5"] == "Champions"


def test_rfm_ties_share_a_score_and_stay_in_range():
    assert analytics.score(pd.Series([1] * 7 + [2, 3, 3])).groupby([1] * 7 + [2, 3, 3]).nunique().eq(1).all()
    r = run(upload())["rfm"]
    assert all(c[k] in (1, 2, 3, 4, 5) for c in r["rows"] for k in "RFM")
    assert sum(s["customers"] for s in r["segments"]) == r["customers"]


def test_cohort_retention():
    df = pd.DataFrame([("A", "2024-12-05"), ("A", "2025-01-06"), ("A", "2025-01-09"), ("B", "2024-12-07"),
                       ("C", "2025-01-28")], columns=["customer_id", "date"]).assign(revenue=1.0)
    df["date"] = pd.to_datetime(df["date"])
    r = tool("cohort", df)
    assert r["cohorts"] == ["2024-12", "2025-01"] and r["sizes"] == [2, 1]
    assert r["retention"] == [[100, 50], [100, None]]  # January's second month has not happened


def test_funnel_from_stage_columns():
    df = pd.DataFrame({"channel": ["Web", "Web", "App"], "visits": [600, 400, 100], "carts": [150, 50, 50],
                       "orders": [60, 40, 10]})
    r = tool("funnel", df)
    web = [x for x in r["rows"] if x["channel"] == "Web"]
    assert r["kind"] == "stages" and [x["value"] for x in web] == [1000, 200, 100]
    assert [x["of_first"] for x in web] == [100, 20, 10] and [x["of_previous"] for x in web] == [None, 20, 50]


def test_funnel_from_repeat_orders():
    df = pd.DataFrame({"channel": ["Web"] * 4 + ["App"], "customer_id": ["A", "A", "A", "B", "A"],
                       "order_id": ["1", "1", "2", "3", "4"], "revenue": [1, 2, 3, 4, 5]})
    r = tool("funnel", df)
    assert r["kind"] == "repeat"
    assert [x["value"] for x in r["rows"] if x["channel"] == "Web"] == [2, 1, 0, 0]


def test_forecast_follows_a_straight_line():
    r = tool("forecast", monthly(range(100, 220, 10)))
    assert [round(f["revenue"], 6) for f in r["forecast"]] == [220, 230, 240]
    assert [f["month"][:7] for f in r["forecast"]] == ["2025-01", "2025-02", "2025-03"]
    assert r["r2"] == pytest.approx(1) and r["forecast"][0]["low"] == pytest.approx(220)


def test_forecast_band_matches_matrix_formula():
    y = np.array([50, 70, 65, 90, 85, 120, 100, 130.0])
    r = tool("forecast", monthly(y))["forecast"]
    X = np.column_stack([np.ones(8), np.arange(8)])
    beta, rss, *_ = np.linalg.lstsq(X, y, rcond=None)
    for step, f in enumerate(r):
        v = np.array([1, 8 + step])
        margin = 2.4469 * np.sqrt(rss[0] / 6 * (1 + v @ np.linalg.inv(X.T @ X) @ v))  # t(0.975, 6)
        assert f["revenue"] == pytest.approx(v @ beta)
        assert f["high"] - f["revenue"] == pytest.approx(margin, rel=1e-3)
    assert r[2]["high"] - r[2]["low"] > r[0]["high"] - r[0]["low"]


@pytest.mark.parametrize("n,expected", [(4, 2.7764), (10, 2.2281), (22, 2.0739), (100, 1.9840)])
def test_t_critical_matches_published_tables(n, expected):
    assert analytics.t_critical(n) == pytest.approx(expected, rel=4e-3)


def test_forecast_needs_history_and_stays_above_zero():
    with pytest.raises(ValueError, match="6 complete months"):
        tool("forecast", monthly([1, 2, 3]))
    r = tool("forecast", monthly([100, 80, 60, 40, 20, 0]))["forecast"]
    assert all(f["revenue"] == 0 and f["low"] == 0 for f in r)


def test_anomalies_high_low_and_none():
    base = [100, 102, 98, 101, 99] * 3
    for odd in (300, -100):
        r = tool("anomalies", monthly([*base, odd]))["monthly"]
        assert [x["revenue"] for x in r["rows"] if x["anomaly"]] == [odd] and r["count"] == 1
    assert tool("anomalies", monthly([5] * 8))["monthly"]["count"] == 0
    for part in ("monthly", "daily"):
        rows = run(upload())["anomalies"][part]["rows"]
        z = pd.Series([x["revenue"] for x in rows])
        z = (z - z.mean()) / z.std()
        assert [x["anomaly"] for x in rows] == (z.abs() > 2).tolist()


def test_correlation():
    df = pd.DataFrame({"revenue": [1, 2, 3, 4], "cost": [2, 4, 6, 8], "returns": [4, 3, 2, 1], "flat": [1] * 4})
    r = tool("correlation", df)
    assert "flat" not in r["columns"]
    m = pd.DataFrame(r["matrix"], r["columns"], r["columns"])
    assert m.loc["revenue", "cost"] == 1 and m.loc["revenue", "returns"] == -1


def test_filters_and_column_choices():
    ds = upload()
    everything, north = run(ds), run(ds, filters={"values": {"region": ["North"]}})
    assert north["kpis"]["cards"][0]["raw"] < everything["kpis"]["cards"][0]["raw"]
    r = run(ds, columns={"revenue": "profit"})
    assert r["kpis"]["cards"][0]["raw"] == pytest.approx(
        pd.read_csv(ROOT / "sample_data" / "sales_customers.csv")["profit"].sum())
    for bad in ({"revenue": "region"}, {"date": "nope"}, {"other": "date"}):
        assert client.post(f"/datasets/{ds['id']}/analytics", json={"columns": bad}).status_code == 400


def test_no_matching_rows_gives_reasons_not_a_crash():
    result = run(upload(), filters={"values": {"region": ["Nowhere"]}})
    assert all(result[n].get("error") for n in analytics.TOOLS)


def test_samples_hold_the_same_sales():
    a, b = (pd.read_csv(ROOT / "sample_data" / n) for n in ("sales.csv", "sales_customers.csv"))
    pd.testing.assert_frame_equal(a, b[a.columns])
    assert b.groupby("order_id")["customer_id"].nunique().eq(1).all()


@pytest.mark.parametrize("sample", ["sales.csv", "sales_customers.csv"])
def test_dashboard_page_draws_every_tab(monkeypatch, sample):
    from streamlit.testing.v1 import AppTest
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    import common
    monkeypatch.setattr(common.httpx, "request",
                        lambda method, url, timeout=None, **kw: client.request(method, url[len(common.API):], **kw))
    ds = upload(sample)
    page = AppTest.from_file(str(ROOT / "frontend" / "views" / "dashboard.py"), default_timeout=60)
    page.session_state["ds"] = ds
    page.session_state["charts"] = ds["default_charts"]
    page.session_state["filters"] = {"values": {}}
    page.run()
    assert not page.exception
    labels = [t.label for t in page.tabs]
    assert labels == ["Charts", "Insights", "Data", "KPI Cards", "Trend", "RFM", "Cohorts", "Funnel",
                      "Forecast", "Anomalies", "Correlation", "P&L", "Cash Flow", "Break-even", "Budget vs Actual",
                      "Scenarios", "DCF Valuation"]
    assert {"Revenue", "Orders", "AOV", "MoM Growth", "Top Product"} <= {m.label for m in page.metric}
    analytics_tabs = page.tabs[3:11]
    assert sum(len(t.info) for t in analytics_tabs) == (3 if sample == "sales.csv" else 0)
    page.radio(key="anomaly_grain").set_value("Day").run()
    page.selectbox(key="f_role_revenue").set_value("profit").run()
    assert not page.exception and not page.error
