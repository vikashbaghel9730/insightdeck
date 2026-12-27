"""Helpers shared by all pages."""
import os
from datetime import datetime

import httpx
import pandas as pd
import plotly.express as px
import streamlit as st

import auth

API = os.getenv("API_URL", "http://127.0.0.1:8000")
APP_URL = auth.app_url()


def api(method, path, **kwargs):
    """Call the backend. Returns None (after showing a message) if the request fails."""
    key = st.session_state.get("api_key")
    headers = {"x-api-key": key} if key else {}
    token = auth.access_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if headers:
        kwargs["headers"] = headers
    try:
        r = httpx.request(method, API + path, timeout=120, **kwargs)
    except httpx.HTTPError:
        st.error("The backend is not running. Start the app with run.sh or run.bat.")
        st.stop()
    if r.is_error:
        try:
            msg = r.json()["detail"]
        except Exception:
            msg = "Something went wrong in the backend."
        st.error(msg if isinstance(msg, str) else "Please fill in all fields correctly.")
        return None
    return r


def load_access():
    """Ask the backend what the signed-in user's plan allows."""
    r = api("GET", "/api/subscription")
    st.session_state.access = r.json() if r else None
    return st.session_state.access


def ai_ready():
    """Whether Claude can be used: there is a key, and the plan includes AI."""
    key = bool(st.session_state.get("api_key"))
    access = st.session_state.get("access")
    if access:
        return access["ai_ready"] or (access["ai"] and key)
    return key or st.session_state.ds["ai"]


def ai_hint():
    access = st.session_state.get("access")
    if access and not access["ai"]:
        return "Upgrade to Pro in Settings"
    return "Add a Claude API key in Settings"


def set_dataset(ds, source, charts=None, filters=None):
    """Make a dataset the current one and reset everything tied to the old one."""
    for key in list(st.session_state):
        if key.startswith("f_"):  # old filter widgets
            del st.session_state[key]
    st.session_state.update(
        ds=ds, source=source, loaded_at=datetime.now(),
        charts=charts if charts is not None else ds["default_charts"],
        preset=filters or {}, filters={"values": {}}, chat=[], pdf=None, csv=None, report=None)


def view():
    """What the backend needs to know about the current screen."""
    return {"filters": st.session_state.filters, "charts": st.session_state.charts}


def require_data():
    """Return the current dataset, or explain how to load one."""
    ds = st.session_state.get("ds")
    if not ds:
        st.info("Load a file, connect a database, or try the sample data from the sidebar.")
        st.stop()
    return ds


def figure(spec, rows):
    """Build a Plotly chart from a chart description and its rows."""
    t = pd.DataFrame(rows)
    if t.empty:
        return None
    if spec["x"] in st.session_state.ds["dates"]:
        t["x"] = pd.to_datetime(t["x"])
    y = spec.get("y") or "rows"
    labels = {"x": spec["x"], "value": y, "color": spec.get("color") or ""}
    color = "color" if "color" in t else None
    kind = spec.get("type", "bar")
    title = f"{y} by {spec['x']}"
    if kind == "heatmap" and color:
        p = t.pivot(index="color", columns="x", values="value")
        return px.imshow(p, title=f"{title} and {spec['color']}", aspect="auto", text_auto=".2s",
                         labels={"x": spec["x"], "y": spec["color"], "color": y})
    if kind == "pie" and not color:
        return px.pie(t, names="x", values="value", title=title, hole=0.4)
    fn = {"line": px.line, "area": px.area}.get(kind, px.bar)
    extra = {"barmode": "group"} if fn is px.bar else {}
    return fn(t, x="x", y="value", color=color, title=title, labels=labels, **extra)


def show_check(check, note=None, hint=""):
    """Badge and details for the double-check of an AI-written text."""
    if note:
        st.caption(note)
    if not check:
        return
    if check["status"] == "verified":
        st.badge("Verified", icon=":material/check_circle:", color="green")
    elif check["status"] == "mismatch":
        st.badge("Mismatch", icon=":material/error:", color="red")
        st.caption("The AI's answer did not match the data, so this one was written by the code.")
    elif check["status"] == "fallback":
        st.badge("AI unavailable", icon=":material/warning:", color="orange")
    else:
        st.badge("Calculated without AI", color="gray")
    with st.expander("How this was checked"):
        st.caption(f"Pandas calculated these from {check['rows_used']:,} rows. {hint}")
        if check["numbers"]:
            st.dataframe(check["numbers"], hide_index=True)
        st.json(check["calculation"], expanded=False)
        for problem in check["problems"]:
            st.caption(f"Rejected draft: {problem}")
