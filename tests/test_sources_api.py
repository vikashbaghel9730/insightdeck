"""Checks for the .env database connections, the /api routes and the Data source list."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("APP_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from backend import data, llm  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)
SECRET = "s3cretpw"


@pytest.fixture(autouse=True)
def clean_setup(monkeypatch, tmp_path):
    """Ignore the real .env values and start with an empty app database."""
    monkeypatch.setattr(llm, "available", lambda: False)
    monkeypatch.setattr(data, "DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("MYSQL_URL", raising=False)


def upload(name="sales.csv"):
    r = client.post("/upload", files={"file": (name, (ROOT / "sample_data" / name).read_bytes())})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def fake_server(monkeypatch, tmp_path):
    """A SQLite file standing in for the database server. Records the address asked for."""
    asked = []
    engine = create_engine(f"sqlite:///{tmp_path / 'server.db'}")
    with engine.begin() as con:
        con.execute(text("CREATE TABLE orders(day TEXT, region TEXT, amount INTEGER)"))
        con.execute(text("INSERT INTO orders VALUES('2025-01-05','North',40),('2025-02-09','South',300)"))
    monkeypatch.setattr(data, "create_engine", lambda url, **kw: asked.append(url) or engine)
    yield asked
    engine.dispose()


@pytest.mark.parametrize("kind,name,url,driver", [
    ("postgresql", "DATABASE_URL", "postgresql://u:p%40ss@db:5432/shop", "postgresql+psycopg2"),
    ("postgresql", "DATABASE_URL", "postgres://u:p%40ss@db:5432/shop", "postgresql+psycopg2"),
    ("mysql", "MYSQL_URL", "mysql://u:p%40ss@db:3306/shop", "mysql+pymysql")])
def test_env_engine_reads_url(monkeypatch, kind, name, url, driver):
    monkeypatch.setenv(name, url)
    made = data.env_engine(kind).url
    assert (made.drivername, made.host, made.database, made.password) == (driver, "db", "shop", "p@ss")


@pytest.mark.parametrize("kind,name", data.ENV_URLS.items())
def test_env_problems_are_explained_without_the_password(monkeypatch, kind, name):
    r = client.get(f"/db/{kind}/tables")
    assert r.status_code == 400 and name in r.json()["detail"]
    scheme = "postgresql" if kind == "postgresql" else "mysql"
    for bad in (f"not a url {SECRET}", f"sqlite:///{SECRET}", f"{scheme}://u:{SECRET}@db:port/x",
                f"{scheme}://u:{SECRET}@127.0.0.1:1/x"):  # the last one is valid, but nothing listens there
        monkeypatch.setenv(name, bad)
        r = client.get(f"/db/{kind}/tables")
        assert r.status_code == 400 and name in r.json()["detail"], (bad, r.text)
        assert SECRET not in r.text


@pytest.mark.parametrize("kind,name", data.ENV_URLS.items())
def test_load_table_from_env_database(monkeypatch, fake_server, kind, name):
    monkeypatch.setenv(name, f"{kind}://u:{SECRET}@db/shop")
    assert client.get(f"/db/{kind}/tables").json() == {"tables": ["orders"]}
    r = client.post(f"/db/{kind}/load", json={"table": "orders"})
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == 2 and r.json()["dates"] == ["day"] and SECRET not in r.text
    assert client.post(f"/db/{kind}/load", json={"table": "nope"}).status_code == 400
    assert all(u.drivername == data.DRIVERS[kind] for u in fake_server)
    assert client.get("/db/oracle/tables").status_code == 422


def test_api_health(monkeypatch):
    assert client.get("/api/health").json() == {
        "ok": True, "ai": False, "databases": {"postgresql": False, "mysql": False}}
    monkeypatch.setenv("MYSQL_URL", f"mysql://u:{SECRET}@db/shop")
    r = client.get("/api/health")
    assert r.json()["databases"] == {"postgresql": False, "mysql": True} and SECRET not in r.text


def test_api_without_data():
    assert client.get("/api/kpis").status_code == 404
    assert client.get("/api/insights").status_code == 404
    assert client.post("/api/ask", json={"question": "revenue by region"}).status_code == 404


def test_api_kpis_insights_ask():
    first, latest = upload("sales.csv"), upload("sales_customers.csv")
    dash = client.post(f"/datasets/{first['id']}/dashboard", json={}).json()
    for route, key in (("/api/kpis", "kpis"), ("/api/insights", "insights")):
        body = client.get(route, params={"dataset_id": first["id"]}).json()
        assert body["dataset_id"] == first["id"] and body[key] == dash[key]
        assert client.get(route).json()["dataset_id"] == latest["id"]
        assert client.get(route, params={"dataset_id": "nope"}).status_code == 404

    question = {"question": "Top 3 products by profit"}
    body = client.post("/api/ask", json={**question, "dataset_id": first["id"]}).json()
    assert body.pop("dataset_id") == first["id"] and len(body["table"]) == 3
    assert body == client.post(f"/datasets/{first['id']}/ask", json=question).json()
    assert client.post("/api/ask", json=question).json()["dataset_id"] == latest["id"]
    assert client.post("/api/ask", json={"question": "what is the weather"}).status_code == 400
    assert client.post("/api/ask", json={}).status_code == 422


def test_data_source_list(monkeypatch, fake_server):
    """Use the real sidebar: every source is offered and an .env database loads."""
    from streamlit.testing.v1 import AppTest
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    import auth
    import common

    class SignedIn:
        def logout(self, *args, **kwargs):
            pass

    monkeypatch.setattr(auth, "require_login", SignedIn)
    monkeypatch.setattr(common.httpx, "request",
                        lambda method, url, timeout=None, **kw: client.request(method, url[len(common.API):], **kw))
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@db/shop")

    def button(label):
        return next(b for b in page.button if b.label == label)

    page = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=30).run()
    assert not page.exception
    assert page.selectbox(key="source_choice").options == ["Upload", "PostgreSQL", "MySQL", "Sample"]

    page.selectbox(key="source_choice").select("PostgreSQL").run()
    assert not page.exception and not page.text_input  # .env is used, so no form
    button("Connect").click().run()
    button("Load table").click().run()
    assert not page.exception and not page.error
    assert page.session_state["ds"]["rows"] == 2 and page.session_state["source"] == "PostgreSQL: orders"

    # MySQL is not in .env: the form appears, and PostgreSQL's tables do not carry over.
    page.selectbox(key="source_choice").select("MySQL").run()
    assert not page.exception and "Host" in [t.label for t in page.text_input]
    assert "Load table" not in [b.label for b in page.button]

    page.selectbox(key="source_choice").select("Sample").run()
    button("Load sample sales").click().run()
    assert not page.exception and page.session_state["source"] == "Sample data: sales.csv"
