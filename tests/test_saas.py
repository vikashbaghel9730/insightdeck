"""Checks for accounts, plan limits, team seats and payments. Supabase and Razorpay are stand-ins (conftest.py)."""
import hashlib
import hmac
import json

import pytest
from conftest import ROOT, WEBHOOK, later
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend import accounts, data, llm
from backend.main import app
from backend.payment import public_app

client = TestClient(app)
CSV = b"date,region,sales\n2025-01-05,North,40\n2025-02-09,South,300\n"


@pytest.fixture(autouse=True)
def clean_setup(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "frontend"))
    monkeypatch.setattr(data, "DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")


@pytest.fixture
def user(services):
    services.uid = services.add_user("a@x.com")
    services.head = {"Authorization": f"Bearer {services.token(services.uid)}"}
    return services


def upload(head, content=CSV):
    return client.post("/upload", files={"file": ("a.csv", content)}, headers=head)


def paid(s, plan="pro", uid=None, **left):
    s.subs[uid or s.uid].update(plan=plan, expires_at=later(**(left or {"days": 30})))


# Access

def test_backend_needs_a_sign_in(user):
    for head in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
        assert upload(head).status_code == 401
        assert client.get("/api/kpis", headers=head).status_code == 401
        assert client.post("/api/create-order", json={"plan": "pro"}, headers=head).status_code == 401
    assert client.get("/api/health").status_code == 200
    accounts._users.clear()
    user.down = True
    assert upload(user.head).status_code == 503


def test_missing_service_key_is_explained(user, monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    r = upload(user.head)
    assert r.status_code == 503 and "SUPABASE_SERVICE_ROLE_KEY" in r.json()["detail"]


def test_free_plan_limits(user):
    sample = (ROOT / "sample_data" / "sales.csv").read_bytes()
    assert upload(user.head, sample).status_code == 200  # sample data does not count
    assert upload(user.head, b"").status_code == 400     # neither does a file that cannot be read
    assert user.subs[user.uid]["uploads_used"] == 0
    assert [upload(user.head).status_code for _ in range(4)] == [200, 200, 200, 402]
    paid(user)
    assert upload(user.head).status_code == 200 and user.subs[user.uid]["uploads_used"] == 3
    paid(user, days=-1)
    r = upload(user.head)
    assert r.status_code == 402 and "Pro plan has ended" in r.json()["detail"]
    user.subs[user.uid].update(plan="free", uploads_used=0)
    assert "trial has ended" in upload(user.head, sample).json()["detail"]


def test_ai_needs_a_paid_plan(user, monkeypatch):
    monkeypatch.setattr(llm, "complete", lambda *a: pytest.fail("Claude was called on the free plan"))
    ds = upload(user.head).json()
    head = {**user.head, "x-api-key": "sk-own"}
    assert not ds["ai"]
    assert client.post(f"/datasets/{ds['id']}/summary", json={}, headers=head).status_code == 402
    r = client.post(f"/datasets/{ds['id']}/ask", json={"question": "sales by region"}, headers=head)
    assert r.status_code == 200 and len(r.json()["table"]) == 2  # answered by the built-in rules
    assert client.get("/api/subscription", headers=user.head).json()["ai_ready"] is False
    paid(user)
    assert client.get("/api/subscription", headers=user.head).json()["ai_ready"] is True
    assert client.get(f"/datasets/{ds['id']}", headers=user.head).json()["ai"] is True


def test_latest_data_and_env_databases_stay_private(user, monkeypatch):
    other = {"Authorization": f"Bearer {user.token(user.add_user('b@x.com'))}"}
    mine = upload(user.head).json()["id"]
    assert client.get("/api/kpis", headers=user.head).json()["dataset_id"] == mine
    assert client.get("/api/kpis", headers=other).status_code == 404
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/shop")
    assert client.get("/api/health").json()["databases"]["postgresql"] is False
    assert client.get("/db/postgresql/tables", headers=user.head).status_code == 403
    assert client.post("/db/postgresql/load", json={"table": "t"}, headers=user.head).status_code == 403
    monkeypatch.setenv("ALLOW_ENV_DATABASES", "true")
    assert client.get("/api/health").json()["databases"]["postgresql"] is True


def test_old_database_file_gets_the_owner_column():
    import sqlite3
    con = sqlite3.connect(data.DB_PATH)
    con.execute("CREATE TABLE datasets(id TEXT PRIMARY KEY, name TEXT, data BLOB)")
    con.execute("INSERT INTO datasets VALUES('old', 'old.csv', x'00')")
    con.commit()
    con.close()
    assert data.latest_dataset_id() == "old"
    with pytest.raises(KeyError):
        data.latest_dataset_id("someone")


# Team seats

def test_team_seats(user):
    def add(email):
        return client.post("/api/team", json={"email": email}, headers=user.head)

    assert add("b@x.com").status_code == 400  # not on the Team plan
    paid(user, "team")
    b, c = user.add_user("b@x.com"), user.add_user("c@x.com", confirmed=False)
    assert add(" B@X.com ").json()["members"] == ["b@x.com"]
    assert [add(e).status_code for e in ("b@x.com", "a@x.com", "nonsense")] == [400, 400, 422]
    assert [add(e).status_code for e in ("c@x.com", "d@x.com", "e@x.com", "f@x.com")] == [200, 200, 200, 400]

    def plan(uid):
        head = {"Authorization": f"Bearer {user.token(uid)}"}
        accounts._plans.clear()
        return client.get("/api/subscription", headers=head).json()

    assert (plan(b)["plan"], plan(b)["role"], plan(b)["ai"], plan(b)["members"]) == ("team", "member", True, [])
    assert plan(c)["plan"] == "free"  # an unconfirmed email cannot claim a seat
    head_b = {"Authorization": f"Bearer {user.token(b)}"}
    assert client.post("/api/team", json={"email": "z@x.com"}, headers=head_b).status_code == 400
    assert client.post("/api/cancel-subscription", headers=head_b).status_code == 400
    client.post("/api/team/remove", json={"email": "b@x.com"}, headers=user.head)
    assert plan(b)["plan"] == "free"
    paid(user, "team", days=-1)
    user.members.append({"owner_id": user.uid, "email": "b@x.com"})
    assert plan(b)["plan"] == "free"


# Payments

def order(s, plan="pro"):
    r = client.post("/api/create-order", json={"plan": plan}, headers=s.head)
    assert r.status_code == 200, r.text
    return r.json()


def event(order_id, amount=49900, name="payment.captured", **changes):
    return {"event": name, "payload": {"payment": {"entity": {
        "id": "pay_1", "order_id": order_id, "amount": amount, "currency": "INR", "status": "captured", **changes}}}}


def send(body, secret=WEBHOOK, target=client):
    raw = json.dumps(body, indent=1).encode()
    sign = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return target.post("/api/webhook", content=raw, headers={"X-Razorpay-Signature": sign})


def test_create_order(user):
    pro, team = order(user), order(user, "team")
    assert (pro["amount"], team["amount"]) == (49900, 199900) and pro["order_id"] in user.payments
    assert "rzp-secret" not in json.dumps(pro)
    assert user.orders[pro["order_id"]]["notes"]["user_id"] == user.uid
    assert client.post("/api/create-order", json={"plan": "free"}, headers=user.head).status_code == 422
    paid(user, "team")
    assert client.post("/api/create-order", json={"plan": "pro"}, headers=user.head).status_code == 400


def test_webhook_activates_once(user):
    oid = order(user)["order_id"]
    assert send(event(oid)).json() == {"status": "activated"}
    ends = user.subs[user.uid]["expires_at"]
    assert user.subs[user.uid]["plan"] == "pro"
    assert send(event(oid, name="order.paid")).json() == {"status": "already done"}
    assert user.subs[user.uid]["expires_at"] == ends
    assert client.post("/api/confirm-order", json={"order_id": oid}, headers=user.head).json() == {"paid": True}
    assert user.subs[user.uid]["expires_at"] == ends


def test_webhook_refuses_bad_events(user, monkeypatch):
    oid = order(user)["order_id"]
    assert send(event(oid), secret="wrong").status_code == 400
    assert client.post("/api/webhook", json=event(oid)).status_code == 400
    for bad in (event(oid, amount=100), event(oid, status="authorized"), event(oid, name="payment.failed"),
                event("order_other"), event(None), event(oid, currency="USD")):
        assert send(bad).json() == {"status": "ignored"}
    assert send({"event": "order.paid"}).status_code == 400
    user.down = True
    assert send(event(oid)).status_code == 503  # Razorpay tries again later
    user.down = False
    assert user.subs[user.uid]["plan"] == "free"
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "")
    assert send(event(oid), secret="").status_code == 503


def test_public_app_only_has_the_webhook(user):
    public = TestClient(public_app)
    assert send(event(order(user)["order_id"]), target=public).json() == {"status": "activated"}
    assert public.get("/api/health").status_code == 404 and public.get("/openapi.json").status_code == 404


def test_confirm_order_asks_razorpay(user):
    oid = order(user)["order_id"]

    def confirm(head=user.head):
        return client.post("/api/confirm-order", json={"order_id": oid}, headers=head)

    assert confirm().json() == {"paid": False} and user.subs[user.uid]["plan"] == "free"
    other = {"Authorization": f"Bearer {user.token(user.add_user('b@x.com'))}"}
    user.orders[oid]["status"] = "paid"
    assert confirm(other).status_code == 404
    assert confirm().json() == {"paid": True} and user.subs[user.uid]["plan"] == "pro"


def test_cancel_keeps_access_until_the_end(user):
    assert client.post("/api/cancel-subscription", headers=user.head).status_code == 400
    paid(user)
    body = client.post("/api/cancel-subscription", headers=user.head).json()
    assert body["cancelled"] and body["active"] and body["ai"]


def test_payment_problems_are_explained(user, monkeypatch):
    monkeypatch.setenv("RAZORPAY_KEY_ID", "")
    r = client.post("/api/create-order", json={"plan": "pro"}, headers=user.head)
    assert r.status_code == 503 and "RAZORPAY_KEY_ID" in r.json()["detail"]


def test_without_supabase():
    r = client.get("/api/subscription")
    assert r.status_code == 400 and "Supabase" in r.json()["detail"]


# The real pages

def open_app(**query):
    page = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=60)
    for key, value in query.items():
        page.query_params[key] = value
    return page


def press(page, label):
    return next(b for b in page.button if b.label == label).click().run()


def sign_in(page, email="a@x.com", password="Passw0rd!"):
    page.text_input[0].input(email)
    page.text_input[1].input(password)
    return press(page, "Sign in")


def html(page):
    return " ".join(h.proto.body for h in page.get("html"))


def test_sign_up_sign_in_and_out(services):
    page = press(open_app().run(), "Get Started")
    assert [t.label for t in page.tabs] == ["Sign in", "Sign up"]
    page.text_input(key="new_email").input("new@x.com")
    page.text_input(key="new_password").input("short")
    press(page, "Create account")
    assert "8 characters" in page.error[0].value and not services.users
    page.text_input(key="new_password").input("Passw0rd!")
    press(page, "Create account")
    assert "Check your email" in page.success[0].value
    sign_in(page, "new@x.com")
    assert "not confirmed" in page.error[0].value
    services.users["id-1"]["confirmed"] = True
    sign_in(page, "new@x.com", "wrong")
    assert page.error and "source_choice" not in page.session_state
    sign_in(page, "new@x.com")
    assert not page.exception and page.session_state["username"] == "new@x.com"
    assert "insightdeck_session" in html(page) and "access_token" not in html(page)
    page.session_state["api_key"] = "sk-secret"
    press(page, "Log out")
    assert not page.exception and "Get Started" in [b.label for b in page.button]
    assert "api_key" not in page.session_state


def test_refresh_keeps_the_session_and_tokens_renew(user, monkeypatch):
    import auth
    page = open_app()
    page.session_state["show_login"] = True
    sign_in(page.run())
    sid = page.session_state["sid"]
    monkeypatch.setattr(auth, "read_cookie", lambda name: sid if name == auth.SESSION_COOKIE else None)
    again = open_app().run()
    assert not again.exception and again.session_state["username"] == "a@x.com"
    session = auth.store()["sessions"][sid]
    session["expires_at"], old = 0, session["access_token"]
    again.switch_page("views/settings.py").run()
    assert not again.exception and session["access_token"] != old
    session["started"] = 0  # a day has passed
    assert "Get Started" in [b.label for b in open_app().run().button]


def test_google_sign_in(services, monkeypatch):
    import auth
    from urllib.parse import parse_qs, urlparse
    uid = services.add_user("g@x.com", provider="google")
    page = open_app(share="abc").run()
    link = page.get("link_button")[0].proto.url
    query = parse_qs(urlparse(link).query)
    assert query["provider"] == ["google"] and query["code_challenge_method"] == ["s256"]
    flow = page.session_state["flow_id"]
    verifier = auth.store()["flows"][flow]["verifier"]
    assert verifier not in link
    services.codes["good"] = (uid, verifier)

    # Another browser has no matching cookie, so the same link does not sign it in.
    other = open_app(code="good").run()
    assert "did not finish" in other.error[0].value and "sid" not in other.session_state

    monkeypatch.setattr(auth, "read_cookie", lambda name: flow if name == auth.FLOW_COOKIE else None)
    back = open_app(code="good").run()
    assert not back.exception and back.session_state["username"] == "g@x.com"
    assert "code" not in back.query_params and back.query_params["share"] in ("abc", ["abc"])
    assert not auth.store()["flows"].get(flow)
    assert "sid" not in open_app(code="good").run().session_state  # works only once


def test_settings_upgrade_flow(user):
    page = open_app()
    page.session_state["show_login"] = True
    sign_in(page.run())
    page.switch_page("views/settings.py").run()
    assert not page.exception and not page.error
    assert {m.label: m.value for m in page.metric}["Current plan"] == "Free trial"
    assert "Change password" in [b.label for b in page.button]
    page.button(key="buy_pro").click().run()
    assert not page.exception
    oid = page.session_state["order"]["order_id"]
    press(page, "I have paid")
    assert "not confirmed" in page.warning[0].value
    user.orders[oid]["status"] = "paid"
    press(page, "I have paid")
    assert not page.exception and "Payment confirmed" in page.success[0].value
    assert {m.label: m.value for m in page.metric}["Uploads left"] == "Unlimited"
    press(page, "Cancel subscription")
    assert "Cancelled" in page.info[0].value and user.subs[user.uid]["cancelled"]

    paid(user, "team")
    page.run()
    page.text_input[0].input("b@x.com")
    press(page, "Add to team")
    assert not page.exception and user.members == [{"owner_id": user.uid, "email": "b@x.com"}]

    page.text_input[-2].input("wrong")
    page.text_input[-1].input("NewPassw0rd")
    press(page, "Change password")
    assert page.error and user.users[user.uid]["password"] == "Passw0rd!"
    page.text_input[-2].input("Passw0rd!")
    page.text_input[-1].input("NewPassw0rd")
    press(page, "Change password")
    assert not page.error and user.users[user.uid]["password"] == "NewPassw0rd"


def test_checkout_page_escapes_values():
    import billing
    page = billing.checkout_page({"key_id": "k", "order_id": "o", "amount": 1, "currency": "INR", "plan": "pro",
                                  "email": "</script><img src=x>@x.com"})
    assert "</script><img" not in page and page.count("</script>") == 2


# Top bar and About page

def test_top_bar_and_about(user):
    page = open_app()
    page.session_state["show_login"] = True
    sign_in(page.run())
    assert 'class="dot red"' in html(page) and ">PRO<" in html(page)
    ds = upload(user.head).json()
    for rows, colour in ((9, "yellow"), (10, "green")):
        import datetime
        page.session_state["ds"] = {**ds, "rows": rows}
        for key, value in {"source": "x", "loaded_at": datetime.datetime.now(), "charts": [], "preset": {},
                           "filters": {"values": {}}, "chat": []}.items():
            page.session_state[key] = value
        page.run()
        assert not page.exception and f'class="dot {colour}"' in html(page)
    page.switch_page("views/about.py").run()
    assert not page.exception and page.title[0].value == "About"
    assert any("Version" in c.value for c in page.caption) and "FastAPI" in " ".join(m.value for m in page.markdown)


def test_schema_locks_the_tables():
    sql = (ROOT / "supabase" / "schema.sql").read_text()
    for name in ("subscriptions", "payments", "team_members"):
        assert f"alter table public.{name} enable row level security" in sql
    assert "from public, anon, authenticated" in sql and "for update to authenticated" not in sql
