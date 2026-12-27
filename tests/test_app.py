import os
import sys
import tempfile
from pathlib import Path

os.environ["APP_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend import analysis, data, llm  # noqa: E402
from backend.main import app  # noqa: E402

llm.available = lambda: False
client = TestClient(app)


def upload():
    with open(ROOT / "sample_data" / "sales.csv", "rb") as f:
        r = client.post("/upload", files={"file": ("sales.csv", f)})
    assert r.status_code == 200, r.text
    return r.json()


def test_upload_dashboard_pdf_share():
    ds = upload()
    assert "date" in ds["dates"] and "revenue" in ds["measures"] and "region" in ds["categories"]
    view = {"filters": {"values": {"region": ["North"]}}, "charts": ds["default_charts"]}
    r = client.post(f"/datasets/{ds['id']}/dashboard", json=view).json()
    assert 0 < r["rows"] < ds["rows"] and r["insights"]
    assert all(c["data"] and not c.get("error") for c in r["charts"])
    pdf = client.post(f"/datasets/{ds['id']}/pdf", json=view)
    assert pdf.content.startswith(b"%PDF")
    token = client.post(f"/datasets/{ds['id']}/share", json=view).json()["token"]
    assert client.get(f"/share/{token}").json()["config"] == view
    assert client.get("/share/nope").status_code == 404


def test_questions():
    ds = upload()

    def ask(q):
        return client.post(f"/datasets/{ds['id']}/ask", json={"question": q})

    r = ask("Show monthly revenue by region").json()
    assert (r["spec"]["x"], r["spec"]["y"], r["spec"]["color"]) == ("date", "revenue", "region")
    r = ask("Top 3 products by profit").json()
    assert r["spec"]["x"] == "product" and len(r["table"]) == 3
    r = ask("Total revenue in North in 2025").json()
    assert r["spec"]["filters"]["values"] == {"region": ["North"]}
    assert ask("what is the weather").status_code == 400


def test_excel_and_indian_formats():
    import io
    import pandas as pd
    buf = io.BytesIO()
    pd.DataFrame({"Order Date": ["05/03/2025", "20/03/2025"], "Sales": ["₹1,200", "₹900"]}).to_excel(buf, index=False)
    df = data.read_file("a.xlsx", buf.getvalue())
    assert df["Sales"].sum() == 2100
    assert df["Order Date"].dt.month.tolist() == [3, 3]


def test_csv_export_and_request_key():
    ds = upload()
    r = client.post(f"/datasets/{ds['id']}/csv", json={"filters": {"values": {"region": ["North"]}}})
    assert r.status_code == 200 and b"North" in r.content and b"South" not in r.content
    token = llm.request_key.set("abc")
    assert llm.api_key() == "abc"
    llm.request_key.reset(token)


def test_amount_quantity_columns():
    csv = (b"date,product,quantity,amount,channel,region\n"
           b"2025-01-05,Pen,2,40,Online,North\n2025-02-09,Book,1,300,Retail,South\n")
    ds = client.post("/upload", files={"file": ("s.csv", csv)}).json()
    assert {"amount", "quantity"} <= set(ds["measures"])
    r = client.post(f"/datasets/{ds['id']}/ask", json={"question": "monthly revenue by region"}).json()
    assert r["spec"]["y"] == "amount" and r["spec"]["color"] == "region"


def fake_ai(monkeypatch, *drafts):
    """Pretend to be Claude: first reply is the calculation, then the drafts in order."""
    plan = '{"type":"bar","x":"region","y":"revenue","agg":"sum","color":null,"filters":{}}'
    replies = iter([plan, *drafts])
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda system, user: next(replies))
    _, df = data.load_dataset(upload()["id"])
    return llm.ask("revenue by region", df), df


def test_double_check_accepts_good_draft(monkeypatch):
    (text, v), df = fake_ai(monkeypatch, "{F1.name} leads with {F1.value} of {TOTAL.value}.")
    top = df.groupby("region")["revenue"].sum()
    assert v["verified"] and top.idxmax() in text
    assert v["numbers"][0]["raw_value"] == top.max()


def test_double_check_retries_then_falls_back(monkeypatch):
    (text, v), _ = fake_ai(monkeypatch, "Sales were 999 lakh, {F1.name} {F1.value}.",
                           "{F1.name} had {F2.value}.")
    assert v["status"] == "mismatch" and not v["verified"] and "999" not in text and v["problems"]


def test_double_check_without_key():
    _, df = data.load_dataset(upload()["id"])
    text, v = llm.ask("revenue by region", df)
    assert v["status"] == "no_ai" and text and v["numbers"]


def test_api_request_shape(monkeypatch):
    sent = {}

    class Reply:
        def raise_for_status(self): pass
        def json(self):
            return {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "ok"}]}

    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: sent.update(kw) or Reply())
    assert llm.complete("s", "u") == "ok"
    assert sent["json"]["model"] == "claude-haiku-5-5"


def test_service_failure_is_not_a_mismatch(monkeypatch):
    def fail(system, user):
        raise llm.httpx.ConnectError("offline")

    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", fail)
    _, df = data.load_dataset(upload()["id"])
    text, v = llm.ask("revenue by region", df)
    assert v["status"] == "fallback" and text and not v["problems"]


def test_verify_answer_catches_wrong_numbers():
    _, df = data.load_dataset(upload()["id"])
    spec = {"x": "region", "y": "revenue", "agg": "sum"}
    value = float(df.loc[df["region"] == "North", "revenue"].sum())
    claim = {"ref": "F1", "label": "North", "field": "value", "raw_value": value}
    good = f"North made {analysis.fmt(value)}."
    assert analysis.verify_answer(good, df, spec, [claim])["status"] == "verified"
    # Wrong calculated value, wrong written value, an extra number, and no numbers at all.
    bad = [(good, [{**claim, "raw_value": value + 1}]), ("North made 1.23M.", [claim]),
           (good + " Up 12%.", [claim]), ("North did well.", [])]
    for text, claims in bad:
        result = analysis.verify_answer(text, df, spec, claims)
        assert result["status"] == "mismatch" and result["problems"], text


def test_recalculation_agrees_with_every_fact():
    """The two separate calculations agree for all groupings, including split and numeric groups."""
    _, df = data.load_dataset(upload()["id"])
    df["year"] = df["date"].dt.year
    specs = [{"x": "date", "y": "revenue", "agg": "sum", "grain": g} for g in (*analysis.FREQ, None, "hour")]
    specs += [{"x": "region", "y": "profit", "agg": a} for a in analysis.AGGS]
    specs += [{"x": "year", "y": None}, {"x": "date", "y": "units", "agg": "sum", "color": "region"},
              {"x": "region", "y": "units", "agg": "sum", "color": "region"}]
    for spec in specs:
        table = analysis.aggregate(df, spec["x"], spec["y"], spec.get("agg", "sum"), spec.get("color"),
                                   spec.get("grain") or "month")
        facts = llm.build_facts(df, spec, table)
        claims = [{"ref": r, "label": f["name"], "field": k, "raw_value": f[k]}
                  for r, f in facts.items() for k in ("value", "share") if k in f]
        text = " ; ".join(f"{c['label']} {analysis.show_number(c['ref'], c['field'], c['raw_value'])}"
                          for c in claims)
        result = analysis.verify_answer(text, df, spec, claims)
        assert result["verified"], (spec, result["problems"][:3])


def test_chat_page_badges(monkeypatch):
    """Draw the real chat page once for each possible result."""
    from streamlit.testing.v1 import AppTest
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    ds = upload()
    turn = client.post(f"/datasets/{ds['id']}/ask", json={"question": "revenue by region"}).json()
    expected = {"verified": "Verified", "mismatch": "Mismatch", "fallback": "AI unavailable",
                "no_ai": "Calculated without AI"}
    page = AppTest.from_file(str(ROOT / "frontend" / "views" / "chat.py"), default_timeout=30)
    page.session_state["ds"] = ds
    page.session_state["chat"] = [
        {**turn, "question": "q", "verification": {**turn["verification"], "status": s}} for s in expected]
    page.run()
    assert not page.exception
    shown = " ".join(m.value for m in page.markdown)
    assert all(label in shown for label in expected.values()), shown


GOOD_SUMMARY = ("Total revenue was {B_TOTAL.value}. {B_F1.name} led revenue with {B_F1.value} ({B_F1.share}). "
                "The best month for revenue was {A_F1.name} at {A_F1.value}.\n"
                "- Review {B_F1.name}.\n- Plan stock early.\n- Track results monthly.")


def fake_summary(monkeypatch, *drafts):
    replies = iter(drafts)
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda system, user: next(replies))
    ds = upload()
    r = client.post(f"/datasets/{ds['id']}/summary", json={})
    assert r.status_code == 200, r.text
    return r.json(), data.load_dataset(ds["id"])[1]


def test_summary_verified(monkeypatch):
    body, df = fake_summary(monkeypatch, GOOD_SUMMARY)
    v = body["verification"]
    assert v["status"] == "verified", v["problems"]
    assert analysis.fmt(df["revenue"].sum()) in body["summary"] and "{" not in body["summary"]
    assert len(v["numbers"]) == 4 and all(n["match"] for n in v["numbers"])


def test_summary_mismatch_shows_code_findings(monkeypatch):
    # A typed number, then a revenue figure described as profit.
    body, df = fake_summary(monkeypatch, "Total revenue was 999.", "Total profit was {B_TOTAL.value}.")
    v = body["verification"]
    assert v["status"] == "mismatch" and "999" not in body["summary"]
    assert "'revenue'" in " ".join(v["problems"])
    assert analysis.insights(df)[0] in body["summary"]


def test_summary_when_ai_is_down(monkeypatch):
    def fail(system, user):
        raise llm.httpx.ConnectError("offline")

    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", fail)
    body = client.post(f"/datasets/{upload()['id']}/summary", json={}).json()
    assert body["verification"]["status"] == "fallback" and body["summary"] and body["note"]


def test_summary_facts_all_recalculate():
    """Every fact offered to the AI passes the recalculation, for several shapes of data."""
    import pandas as pd
    _, df = data.load_dataset(upload()["id"])
    unfinished = df[df["date"] < df["date"].max().replace(day=10)]
    shapes = [df, unfinished, df.drop(columns="date"), df[["date", "revenue"]], df[["region", "channel"]],
              df[["revenue"]], df.assign(revenue=df["revenue"].where(df.index % 3 > 0)),
              pd.DataFrame({"region": ["A", "B"], "price": [2.5, 4.0]})]
    for shape in shapes:
        sources = llm.summary_sources(shape)
        assert sources, list(shape.columns)
        for s in sources:
            claims = [{"ref": r, "label": f["name"], "field": k, "raw_value": f[k]}
                      for r, f in s["facts"].items() for k in ("value", "share") if k in f]
            text = " ; ".join(f"{c['label']} {analysis.show_number(c['ref'], c['field'], c['raw_value'])}"
                              for c in claims)
            result = analysis.verify_answer(text, s["data"], s["spec"], claims)
            assert result["verified"], (s["spec"], result["problems"][:3])


def test_dashboard_summary_badge(monkeypatch):
    """Press the real button on the real page, with only Claude's reply faked."""
    from streamlit.testing.v1 import AppTest
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    import common
    monkeypatch.setattr(common.httpx, "request",
                        lambda method, url, timeout=None, **kw: client.request(method, url[len(common.API):], **kw))
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", lambda system, user: GOOD_SUMMARY)
    ds = upload()
    page = AppTest.from_file(str(ROOT / "frontend" / "views" / "dashboard.py"), default_timeout=30)
    page.session_state["ds"] = ds
    page.session_state["charts"] = ds["default_charts"]
    page.session_state["filters"] = {"values": {}}
    page.run()
    next(b for b in page.button if b.label == "Write AI summary").click().run()
    assert not page.exception
    assert any("Verified" in m.value for m in page.markdown)
