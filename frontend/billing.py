"""The Subscription section on the Settings page, including Razorpay Checkout."""
import json
from datetime import datetime

import streamlit as st

from common import api, load_access

PLANS = {"pro": ("Pro", "₹499 a month", "Unlimited uploads and AI"),
         "team": ("Team", "₹1,999 a month", "Everything in Pro for 5 people")}


def checkout_page(order):
    """A small page that opens Razorpay's payment window."""
    options = {"key": order["key_id"], "order_id": order["order_id"], "amount": order["amount"],
               "currency": order["currency"], "name": "InsightDeck",
               "description": f"{PLANS[order['plan']][0]} plan, 1 month", "prefill": {"email": order["email"]},
               "theme": {"color": "#4F8CFF"}}
    # "<" is escaped so that no value can close the script tag.
    data = json.dumps(options).replace("<", "\\u003c")
    return f"""<!DOCTYPE html>
<body style="font-family: sans-serif; background: #fff; color: #191919; padding: 16px">
<p id="status">Opening Razorpay...</p>
<button id="open" style="padding: 10px 18px; font-size: 1rem">Open payment window</button>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script>
<script>
const note = text => document.getElementById("status").textContent = text;
const options = {data};
options.handler = () => {{
  note("Payment received. Press \\"I have paid\\" below.");
  document.getElementById("open").remove();
}};
options.modal = {{ondismiss: () => note("The payment window was closed.")}};
if (window.Razorpay) {{
  const checkout = new Razorpay(options);
  checkout.on("payment.failed", () => note("The payment failed. You can try again."));
  document.getElementById("open").onclick = () => checkout.open();
  checkout.open();
}} else {{
  note("Razorpay could not be loaded. Check your internet connection or ad blocker.");
}}
</script></body>"""


def pay():
    order = st.session_state.order
    st.iframe(checkout_page(order), height=680)
    done, close, _ = st.columns([1, 1, 2])
    if done.button("I have paid", type="primary"):
        r = api("POST", "/api/confirm-order", json={"order_id": order["order_id"]})
        if r and r.json()["paid"]:
            del st.session_state.order
            st.session_state.flash = f"Payment confirmed. You are on the {PLANS[order['plan']][0]} plan."
            st.rerun()
        elif r:
            st.warning("Razorpay has not confirmed this payment yet. Wait a minute and press the button again.")
    if close.button("Close checkout"):
        del st.session_state.order
        st.rerun()


def team(a):
    st.markdown(f"**Team seats:** {len(a['members']) + 1} of {a['seats']} used, counting yours")
    for email in a["members"]:
        name, button = st.columns([4, 1])
        name.text(email)
        if button.button("Remove", key=f"seat_{email}") and api("POST", "/api/team/remove", json={"email": email}):
            st.rerun()
    if len(a["members"]) + 1 < a["seats"]:
        with st.form("add_seat", clear_on_submit=True):
            email = st.text_input("Teammate's email")
            if st.form_submit_button("Add to team") and api("POST", "/api/team", json={"email": email}):
                st.rerun()
        st.caption("They get access when they sign up with this email address. No email is sent.")


def show():
    st.subheader("Subscription")
    a = load_access()
    if not a:
        return
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))
    paid = a["plan"] in PLANS
    ends = datetime.fromisoformat(a["expires_at"]).astimezone().strftime("%d %b %Y")
    left = "Unlimited" if a["uploads_left"] is None else f"{a['uploads_left']} of 3"
    for col, (label, value) in zip(st.columns(3), [
            ("Current plan", PLANS[a["plan"]][0] if paid else "Free trial"),
            ("Expires" if a["active"] else "Expired", ends), ("Uploads left", left if a["active"] else "None")]):
        col.metric(label, value, border=True)

    if a["role"] == "member":
        st.info("Your seat is paid for by your team's owner.")
        return
    if a["active"] and a["cancelled"]:
        st.info(f"Cancelled. You keep access until {ends}. Pay again at any time to continue.")
    if a["active"] and a["plan"] == "team":
        team(a)

    if "order" in st.session_state:
        pay()
        return
    offers = ["team"] if a["active"] and a["plan"] == "team" else ["pro", "team"]
    for col, plan in zip(st.columns(2), offers):
        name, price, what = PLANS[plan]
        with col.container(border=True):
            st.markdown(f"**{name}**, {price}")
            st.caption(what)
            verb = "Renew" if a["plan"] == plan else "Upgrade to"
            if st.button(f"{verb} {name}", type="primary", key=f"buy_{plan}"):
                r = api("POST", "/api/create-order", json={"plan": plan})
                if r:
                    st.session_state.order = r.json()
                    st.rerun()
    st.caption("Each payment covers one month and does not renew by itself. Renewing early adds a month to the time "
               "left. Changing to a different plan starts a new month today, and days left on the old plan are lost.")
    if paid and a["active"] and not a["cancelled"]:
        if st.button("Cancel subscription", help=f"You keep access until {ends}. Nothing is refunded."):
            if api("POST", "/api/cancel-subscription"):
                st.rerun()
