"""Who is calling, and what their plan allows. Accounts and subscriptions live in Supabase.

Only the backend holds SUPABASE_SERVICE_ROLE_KEY, which can change any row. Users can only read their own
subscription (see supabase/schema.sql), so nobody can upgrade themselves without paying.
Without SUPABASE_URL these checks are off, and the backend must stay private.
"""
import os
import time
from contextvars import ContextVar
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import llm

FREE_UPLOADS = 3
TEAM_SEATS = 5  # including the owner
PAID = ("pro", "team")
USER_SECONDS, PLAN_SECONDS = 60, 30  # how long answers from Supabase are reused

current: ContextVar[dict | None] = ContextVar("current", default=None)
_users, _plans = {}, {}
router = APIRouter()


class NotSignedIn(Exception):
    pass


class Unavailable(Exception):
    """An outside service failed or is not set up. The message is safe to show."""


def setting(name) -> str:
    return os.getenv(name, "").strip()


def configured() -> bool:
    return bool(setting("SUPABASE_URL") and setting("SUPABASE_ANON_KEY"))


def shared_databases_allowed() -> bool:
    """Anyone can sign up, so the owner's databases in .env are not offered to them unless asked for."""
    return not configured() or setting("ALLOW_ENV_DATABASES").lower() == "true"


def table(method, path, **kwargs):
    """Call the Supabase database as the service role."""
    key = setting("SUPABASE_SERVICE_ROLE_KEY")
    if not configured() or not key:
        raise Unavailable("Set SUPABASE_URL, SUPABASE_ANON_KEY and SUPABASE_SERVICE_ROLE_KEY, then restart.")
    headers = {"apikey": key, "Authorization": f"Bearer {key}", **kwargs.pop("headers", {})}
    try:
        r = httpx.request(method, f"{setting('SUPABASE_URL').rstrip('/')}/rest/v1/{path}",
                          headers=headers, timeout=15, **kwargs)
        r.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise Unavailable("Supabase refused a request. Check the service role key and that "
                          "supabase/schema.sql has been run.") from exc
    except httpx.HTTPError as exc:
        raise Unavailable("Supabase did not answer. Try again in a moment.") from exc
    return r.json() if r.content else None


def remember(cache, key, seconds, load):
    now = time.time()
    hit = cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    value = load()
    for old in [k for k, (until, _) in list(cache.items()) if until <= now]:
        cache.pop(old, None)
    cache[key] = (now + seconds, value)
    return value


def fetch_user(token):
    try:
        r = httpx.get(f"{setting('SUPABASE_URL').rstrip('/')}/auth/v1/user", timeout=15,
                      headers={"apikey": setting("SUPABASE_ANON_KEY"), "Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise Unavailable("Supabase did not answer. Try again in a moment.") from exc
    if r.status_code in (400, 401, 403, 404):
        raise NotSignedIn
    if r.is_error:
        raise Unavailable("Supabase could not check your sign-in. Try again in a moment.")
    body = r.json()
    return {"id": body["id"], "email": (body.get("email") or "").lower(),
            "confirmed": bool(body.get("email_confirmed_at"))}


def identify(token):
    """Turn a sign-in token into {"id", "email", "confirmed"}. Supabase checks the token."""
    if not token:
        raise NotSignedIn
    return remember(_users, token, USER_SECONDS, lambda: fetch_user(token))


def is_active(row):
    return datetime.fromisoformat(row["expires_at"]) > datetime.now(timezone.utc)


def load_access(person):
    where = {"user_id": f"eq.{person['id']}"}
    rows = table("GET", "subscriptions", params=where)
    if not rows:  # normally made by a trigger when the user signs up
        table("POST", "subscriptions", json={"user_id": person["id"]},
              headers={"Prefer": "resolution=ignore-duplicates"})
        rows = table("GET", "subscriptions", params=where)
    row, role = rows[0], "owner"
    # The email must be confirmed. Otherwise anyone could claim a colleague's seat by typing their address.
    if not (row["plan"] in PAID and is_active(row)) and person["confirmed"]:
        seats = table("GET", "team_members", params={"email": f"eq.{person['email']}"})
        if seats:
            owners = ",".join(s["owner_id"] for s in seats)
            teams = [t for t in table("GET", "subscriptions", params={
                "user_id": f"in.({owners})", "plan": "eq.team", "order": "expires_at.desc"}) if is_active(t)]
            if teams:
                row, role = teams[0], "member"
    active, paid = is_active(row), row["plan"] in PAID
    return {"plan": row["plan"], "expires_at": row["expires_at"], "active": active, "role": role,
            "cancelled": row["cancelled"], "uploads_used": row["uploads_used"], "ai": active and paid,
            "uploads_left": None if paid else max(0, FREE_UPLOADS - row["uploads_used"])}


def access(person, fresh=False):
    if fresh:
        forget(person["id"])
    return remember(_plans, person["id"], PLAN_SECONDS, lambda: load_access(person))


def forget(user_id):
    _plans.pop(user_id, None)


def check_can_load():
    """Stop a data load that the plan does not include. 402 means "payment required"."""
    person = current.get()
    if not person:
        return
    a = access(person, fresh=True)
    if not a["active"]:
        what = "Your free trial" if a["plan"] == "free" else f"Your {a['plan'].capitalize()} plan"
        raise HTTPException(402, f"{what} has ended. Choose a plan in Settings to load data.")
    if a["uploads_left"] == 0:
        raise HTTPException(402, f"The free plan includes {FREE_UPLOADS} uploads. Upgrade in Settings for more.")


def count_load():
    """Use up one of the free uploads. The database does it in one step, so two at once cannot both slip through."""
    person = current.get()
    if not person or access(person)["uploads_left"] is None:
        return
    used = table("POST", "rpc/use_upload", json={"p_user": person["id"], "p_limit": FREE_UPLOADS})
    forget(person["id"])
    if not used:
        raise HTTPException(402, f"The free plan includes {FREE_UPLOADS} uploads. Upgrade in Settings for more.")


def signed_in():
    person = current.get()
    if not person:
        raise HTTPException(400, "Subscriptions need Supabase. Add the SUPABASE_ settings to .env and restart.")
    return person


def own_paid_plan(person, *plans):
    a = access(person, fresh=True)
    if not (a["active"] and a["role"] == "owner" and a["plan"] in plans):
        raise HTTPException(400, f"You do not have an active {' or '.join(p.capitalize() for p in plans)} plan.")
    return a


def seats_of(person):
    return [m["email"] for m in table("GET", "team_members", params={
        "owner_id": f"eq.{person['id']}", "order": "email"})]


@router.get("/api/subscription")
def subscription():
    person = signed_in()
    a = access(person, fresh=True)
    owns_team = a["active"] and a["plan"] == "team" and a["role"] == "owner"
    llm.allowed.set(a["ai"])
    return {**a, "email": person["email"], "ai_ready": llm.available(), "seats": TEAM_SEATS,
            "members": seats_of(person) if owns_team else []}


@router.post("/api/cancel-subscription")
def cancel():
    """Plans are paid month by month and never renew by themselves, so access simply runs to the end date."""
    person = signed_in()
    own_paid_plan(person, *PAID)
    table("PATCH", "subscriptions", params={"user_id": f"eq.{person['id']}"}, json={"cancelled": True})
    return access(person, fresh=True)


class Member(BaseModel):
    email: str = Field(max_length=254, pattern=r"^\s*[^@\s,]+@[^@\s,]+\.[^@\s,]+\s*$")


@router.post("/api/team")
def add_member(member: Member):
    person, email = signed_in(), member.email.strip().lower()
    own_paid_plan(person, "team")
    members = seats_of(person)
    if email == person["email"] or email in members:
        raise HTTPException(400, "This person is already in your team.")
    if len(members) + 1 >= TEAM_SEATS:
        raise HTTPException(400, f"All {TEAM_SEATS} seats are taken, counting yours. Remove someone first.")
    table("POST", "team_members", json={"owner_id": person["id"], "email": email})
    return {"members": seats_of(person)}


@router.post("/api/team/remove")
def remove_member(member: Member):
    person = signed_in()
    table("DELETE", "team_members", params={"owner_id": f"eq.{person['id']}",
                                            "email": f"eq.{member.email.strip().lower()}"})
    return {"members": seats_of(person)}
