"""Razorpay payments. One order pays for one month of a plan.

Two routes can mark an order as paid, and whichever comes second changes nothing:
  - /api/webhook        Razorpay calls it. It needs a public address.
  - /api/confirm-order  The app calls it after checkout, and the backend asks Razorpay about the order.
                        This works on hosts where the backend is private.

To receive webhooks without exposing the rest of the backend, run only the webhook route:
  uvicorn backend.payment:public_app --port 8001
"""
import hashlib
import hmac
import json
import secrets
from typing import Literal

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import accounts
from .accounts import Unavailable, setting, table

load_dotenv()

RAZORPAY = "https://api.razorpay.com/v1"
AMOUNTS = {"pro": 49_900, "team": 199_900}  # in paise a month: 499 and 1999 INR

router = APIRouter()
webhook_router = APIRouter()


def razorpay(method, path, **kwargs):
    key, secret = setting("RAZORPAY_KEY_ID"), setting("RAZORPAY_KEY_SECRET")
    if not key or not secret:
        raise Unavailable("Payments are not set up. Add RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET, then restart.")
    try:
        r = httpx.request(method, f"{RAZORPAY}/{path}", auth=(key, secret), timeout=20, **kwargs)
        r.raise_for_status()
    except httpx.HTTPStatusError as exc:
        reason = "refused the API keys" if exc.response.status_code == 401 else "could not process the request"
        raise Unavailable(f"Razorpay {reason}.") from exc
    except httpx.HTTPError as exc:
        raise Unavailable("Razorpay did not answer. Try again in a moment.") from exc
    return r.json()


def activate(order, payment_id=None):
    """Mark the order as paid and add a month. The database makes sure this happens once per order."""
    done = table("POST", "rpc/activate_order", json={"p_order": order["order_id"], "p_payment": payment_id})
    accounts.forget(order["user_id"])
    return bool(done)


class OrderRequest(BaseModel):
    plan: Literal["pro", "team"]


class ConfirmRequest(BaseModel):
    order_id: str


@router.post("/api/create-order")
def create_order(body: OrderRequest):
    person = accounts.signed_in()
    a = accounts.access(person, fresh=True)
    if body.plan == "pro" and a["active"] and a["plan"] == "team":
        raise HTTPException(400, "Your Team plan already includes everything in Pro. "
                                 "You can choose Pro once Team has ended.")
    # The price comes from the server, never from the browser.
    amount = AMOUNTS[body.plan]
    order = razorpay("POST", "orders", json={
        "amount": amount, "currency": "INR", "receipt": secrets.token_hex(8),
        "notes": {"user_id": person["id"], "plan": body.plan}})
    table("POST", "payments", json={"order_id": order["id"], "user_id": person["id"], "plan": body.plan,
                                    "amount": amount})
    return {"order_id": order["id"], "amount": amount, "currency": "INR", "plan": body.plan,
            "key_id": setting("RAZORPAY_KEY_ID"), "email": person["email"]}


@router.post("/api/confirm-order")
def confirm_order(body: ConfirmRequest):
    person = accounts.signed_in()
    rows = table("GET", "payments", params={"order_id": f"eq.{body.order_id}", "user_id": f"eq.{person['id']}"})
    if not rows:
        raise HTTPException(404, "This order was not found.")
    if not rows[0]["paid_at"]:
        if razorpay("GET", f"orders/{rows[0]['order_id']}")["status"] != "paid":
            return {"paid": False}
        activate(rows[0])
    accounts.forget(person["id"])
    return {"paid": True}


def handle_event(event):
    if event.get("event") not in ("payment.captured", "order.paid"):
        return "ignored"
    paid = event["payload"]["payment"]["entity"]
    rows = table("GET", "payments", params={"order_id": f"eq.{paid['order_id']}"}) if paid.get("order_id") else []
    # The Razorpay account may also take payments that have nothing to do with this app.
    if not rows or paid["status"] != "captured":
        return "ignored"
    if (paid["amount"], paid["currency"]) != (rows[0]["amount"], "INR"):
        return "ignored"
    return "activated" if activate(rows[0], paid["id"]) else "already done"


@webhook_router.post("/api/webhook")
async def webhook(request: Request):
    secret = setting("RAZORPAY_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "RAZORPAY_WEBHOOK_SECRET is not set.")
    raw = await request.body()  # the signature covers these exact bytes
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    sent = request.headers.get("x-razorpay-signature", "")
    if not hmac.compare_digest(expected.encode(), sent.encode()):
        raise HTTPException(400, "The signature is wrong.")
    try:
        event = json.loads(raw)
        # If Supabase is down this answers 503, and Razorpay sends the event again later.
        return {"status": await run_in_threadpool(handle_event, event)}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "This event could not be read.")


def service_down(_: Request, exc: Unavailable):
    return JSONResponse({"detail": str(exc)}, status_code=503)


public_app = FastAPI(title="InsightDeck payment webhook", docs_url=None, redoc_url=None, openapi_url=None)
public_app.include_router(webhook_router)
public_app.add_exception_handler(Unavailable, service_down)


@public_app.get("/health")
def health():
    return {"ok": True}
