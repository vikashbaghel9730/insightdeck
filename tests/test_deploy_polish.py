"""Checks for the landing page, the one-page PDF report and the deployment files."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("APP_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

from backend import analysis, data, export, llm  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_setup(monkeypatch):
    """Ignore the real settings."""
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    monkeypatch.setattr(llm, "available", lambda: False)


def upload():
    r = client.post("/upload", files={"file": ("sales.csv", (ROOT / "sample_data" / "sales.csv").read_bytes())})
    assert r.status_code == 200, r.text
    return r.json()


def open_app():
    return AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=30)


def test_landing_then_login(services):
    page = open_app().run()
    assert not page.exception
    assert "AI-Powered Business Analytics" in " ".join(h.proto.body for h in page.get("html"))
    assert sum(m.value.startswith("###") for m in page.markdown) == 3
    assert not page.text_input  # no login form yet

    next(b for b in page.button if b.label == "Get Started").click().run()
    assert not page.exception and page.text_input[0].label == "Email"


def test_login_without_supabase_is_explained():
    page = open_app().run()
    next(b for b in page.button if b.label == "Get Started").click().run()
    assert not page.exception and "SUPABASE_URL" in page.error[0].value and not page.text_input


def test_shared_link_skips_landing(services):
    page = open_app()
    page.query_params["share"] = "abc"
    page.run()
    assert not page.exception and page.text_input[0].label == "Email"


def pages(pdf):
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


def test_report_contents(monkeypatch):
    """Record the text put on the page: every KPI, exactly three insights and one chart."""
    texts, images = [], []
    real_paragraph, real_chart = export.Paragraph, export.chart_png
    monkeypatch.setattr(export, "Paragraph", lambda t, *a, **k: texts.append(t) or real_paragraph(t, *a, **k))
    monkeypatch.setattr(export, "chart_png", lambda df, spec: images.append(spec) or real_chart(df, spec))
    ds = upload()
    view = {"filters": {"values": {"region": ["North"]}}, "charts": ds["default_charts"]}
    r = client.post(f"/datasets/{ds['id']}/report", json=view)
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and pages(r.content) == 1

    df = data.apply_filters(data.load_dataset(ds["id"])[1], view["filters"])
    for card in analysis.kpis(df):
        assert card["label"] in texts and card["value"] in texts
    assert {"Orders", "AOV", "MoM Growth", "Top Product"} <= set(texts) and "Revenue" not in texts
    assert sum(t in analysis.insights(df) for t in texts) == 3
    assert images == [ds["default_charts"][0]]
    assert any("region: North" in t for t in texts)


def test_report_with_unusual_data():
    ds = upload()
    url = f"/datasets/{ds['id']}/report"
    # No charts on the dashboard, a broken chart, and filters that match nothing.
    assert client.post(url, json={}).status_code == 200
    assert client.post(url, json={"charts": [{"x": "nope"}]}).status_code == 200
    assert client.post(url, json={"filters": {"values": {"region": ["Mars"]}}}).status_code == 400
    # Very long names, markup, the rupee sign, no dates, and a single text column.
    for df in (pd.DataFrame({"product": ["<b>&" + "x" * 500, "₹ B"], "Sales ₹" + "y" * 200: [1.5, 2]}),
               pd.DataFrame({"note": ["a", "b", "c"]})):
        pdf = export.build_report("n" * 400 + "<i>", df, [])
        assert pdf.startswith(b"%PDF") and pages(pdf) == 1


def test_top_insights_puts_remarks_last(monkeypatch):
    notes = ["2025-12 looks incomplete, so it is left out.", "Trend: a", "Check: 3 rows", "Best month", "Anomaly: b"]
    monkeypatch.setattr(analysis, "insights", lambda df: notes)
    assert analysis.top_insights(None) == ["Trend: a", "Best month", "Anomaly: b"]
    assert analysis.top_insights(None, 4)[3] == notes[0]


def test_reports_page_button(monkeypatch):
    import common
    monkeypatch.setattr(common.httpx, "request",
                        lambda method, url, timeout=None, **kw: client.request(method, url[len(common.API):], **kw))
    ds = upload()
    page = AppTest.from_file(str(ROOT / "frontend" / "views" / "reports.py"), default_timeout=30)
    page.session_state["ds"] = ds
    page.session_state["charts"] = ds["default_charts"]
    page.session_state["filters"] = {"values": {}}
    page.session_state["f_chosen_columns"] = {"product": "region"}
    page.run()
    next(b for b in page.button if b.label == "Generate PDF Report").click().run()
    assert not page.exception and not page.error
    assert page.session_state["report"][0].startswith(b"%PDF")
    assert len(page.get("download_button")) == 1


def test_deployment_files():
    """Things that would leak secrets or stop the containers from starting."""
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert {".env", "data/", "*.db", ".streamlit/secrets.toml"} <= set(ignored)
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY") and "--from" not in line:
            for source in line.split()[1:-1]:
                assert (ROOT / source).exists(), source
        if line.strip().startswith(("CMD", "ENTRYPOINT")):
            json.loads(line.strip().split(" ", 1)[1])  # a bad list is silently run as text instead
    for script in ("deploy.sh", "docker-entrypoint.sh", "run.sh"):
        assert b"\r" not in (ROOT / script).read_bytes(), script
