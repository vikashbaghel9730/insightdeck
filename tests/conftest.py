"""Shared by all tests: keep the real .env out, and a stand-in for Supabase and Razorpay."""
import json
import os
import re
import secrets
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# An empty value stops load_dotenv() from filling it in from .env. This must run before the app is imported.
SETTINGS = ["SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET",
            "RAZORPAY_WEBHOOK_SECRET", "ALLOW_ENV_DATABASES", "START_BACKEND", "APP_URL", "RENDER_EXTERNAL_URL"]
os.environ.update({name: "" for name in SETTINGS})
os.environ.setdefault("APP_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pytest  # noqa: E402

SUPABASE, SERVICE, WEBHOOK = "https://test.supabase.co", "service-key", "hook-secret"


def later(**kwargs):
    return (datetime.now(timezone.utc) + timedelta(**kwargs)).isoformat()


class Services:
    """Answers the calls the app makes to Supabase and Razorpay, following supabase/schema.sql."""

    def __init__(self):
        self.users, self.tokens, self.subs, self.payments, self.members = {}, {}, {}, {}, []
        self.orders, self.codes, self.calls, self.down = {}, {}, [], False

    def add_user(self, email, password="Passw0rd!", confirmed=True, provider="email"):
        uid = f"id-{len(self.users) + 1}"
        self.users[uid] = {"id": uid, "email": email, "password": password, "confirmed": confirmed,
                           "app_metadata": {"providers": [provider]}}
        self.subs[uid] = {"user_id": uid, "plan": "free", "expires_at": later(days=7), "uploads_used": 0,
                          "cancelled": False}
        return uid

    def token(self, uid):
        token = secrets.token_hex(8)
        self.tokens[token] = uid
        return token

    def session(self, uid):
        u = self.users[uid]
        return {"access_token": self.token(uid), "refresh_token": "refresh-" + uid, "expires_in": 3600,
                "user": {k: u[k] for k in ("id", "email", "app_metadata")}}

    def handle(self, method, url, headers=None, params=None, body=None, auth=None):
        self.calls.append((method, url))
        if self.down:
            raise httpx.ConnectError("down")
        headers, params, body = headers or {}, dict(params or {}), body or {}
        if url.startswith("https://api.razorpay.com/v1/orders"):
            assert auth == ("rzp_test_1", "rzp-secret")
            if method == "POST":
                order = {"id": f"order_{len(self.orders) + 1}", "status": "created", **body}
                self.orders[order["id"]] = order
                return 200, order
            return 200, self.orders[url.rsplit("/", 1)[1]]
        assert url.startswith(SUPABASE), url
        path = url[len(SUPABASE):]
        return self.auth(method, path[9:], headers, params, body) if path.startswith("/auth/v1/") \
            else self.rest(method, path[9:], headers, params, body)

    def auth(self, method, path, headers, params, body):
        assert headers["apikey"] == "anon-key"
        uid = self.tokens.get(headers.get("Authorization", "")[7:])
        if path == "signup":
            return 200, {"id": self.add_user(body["email"], body["password"], confirmed=False)}
        if path == "token":
            kind = params["grant_type"]
            if kind == "password":
                found = [u for u in self.users.values()
                         if (u["email"], u["password"]) == (body["email"], body["password"])]
                if not found:
                    return 400, {"error_code": "invalid_credentials", "msg": "Invalid login credentials"}
                if not found[0]["confirmed"]:
                    return 400, {"error_code": "email_not_confirmed", "msg": "Email not confirmed"}
                return 200, self.session(found[0]["id"])
            if kind == "pkce":
                match = self.codes.get(body["auth_code"])
                return (200, self.session(match[0])) if match and match[1] == body["code_verifier"] \
                    else (400, {"msg": "bad code"})
            uid = body["refresh_token"][8:]
            return (200, self.session(uid)) if uid in self.users else (400, {"msg": "bad refresh token"})
        if not uid:
            return 401, {"msg": "invalid JWT"}
        if path == "user" and method == "PUT":
            self.users[uid]["password"] = body["password"]
        if path == "logout":
            return 204, None
        u = self.users[uid]
        return 200, {"id": uid, "email": u["email"], "email_confirmed_at": later() if u["confirmed"] else None}

    def rest(self, method, path, headers, params, body):
        assert headers["apikey"] == SERVICE and headers["Authorization"] == f"Bearer {SERVICE}"
        if path == "rpc/use_upload":
            s = self.subs[body["p_user"]]
            ok = s["uploads_used"] < body["p_limit"]
            s["uploads_used"] += ok
            return 200, ok
        if path == "rpc/activate_order":
            p = self.payments[body["p_order"]]
            if p["paid_at"]:
                return 200, False
            p["paid_at"], s = later(), self.subs[p["user_id"]]
            renew = s["plan"] == p["plan"] and s["expires_at"] > later()
            start = datetime.fromisoformat(s["expires_at"]) if renew else datetime.now(timezone.utc)
            s.update(plan=p["plan"], cancelled=False, expires_at=(start + timedelta(days=30)).isoformat())
            return 200, True
        rows = {"subscriptions": list(self.subs.values()), "payments": list(self.payments.values()),
                "team_members": self.members}[path]
        if method == "POST":
            if path == "payments":
                self.payments[body["order_id"]] = {"paid_at": None, **body}
            elif path == "team_members":
                self.members.append(body)
            return 201, None
        for key, test in params.items():
            if key != "order":
                kind, value = test.split(".", 1)
                allowed = value.strip("()").split(",") if kind == "in" else [value]
                rows = [r for r in rows if str(r[key]) in allowed]
        if method == "PATCH":
            for r in rows:
                r.update(body)
        if method == "DELETE":
            self.members[:] = [m for m in self.members if m not in rows]
        return 200, json.loads(json.dumps(rows))


@pytest.fixture
def services(monkeypatch):
    """Turn on Supabase and Razorpay, with every outside call answered by the stand-in."""
    from backend import accounts
    fake = Services()
    for name, value in {"SUPABASE_URL": SUPABASE, "SUPABASE_ANON_KEY": "anon-key", "SUPABASE_SERVICE_ROLE_KEY": SERVICE,
                        "RAZORPAY_KEY_ID": "rzp_test_1", "RAZORPAY_KEY_SECRET": "rzp-secret",
                        "RAZORPAY_WEBHOOK_SECRET": WEBHOOK}.items():
        monkeypatch.setenv(name, value)

    def request(method, url, headers=None, params=None, json=None, auth=None, timeout=None, **kwargs):
        if re.match(r"http://127\.0\.0\.1:8000", url):  # the frontend calling the backend
            from fastapi.testclient import TestClient
            from backend.main import app
            if json is not None:
                kwargs["json"] = json
            return TestClient(app).request(method, url[21:], headers=headers, params=params, **kwargs)
        status, body = fake.handle(method, url, headers, params, json, auth)
        return httpx.Response(status, json=body, request=httpx.Request(method, url)) if body is not None \
            else httpx.Response(status, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(httpx, "get", lambda url, **kwargs: request("GET", url, **kwargs))
    accounts._users.clear()
    accounts._plans.clear()
    return fake
