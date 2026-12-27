"""Entry point: landing page, login, branding, sidebar (data + filters), top bar and page navigation."""
import html
import os
import subprocess
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

import streamlit as st

import auth
from common import api, load_access, set_dataset

HERE = Path(__file__).parent
SAMPLES = HERE.parent / "sample_data"

st.set_page_config(page_title="InsightDeck Pro", page_icon="📊", layout="wide")
st.html(f"<style>{(HERE / 'assets' / 'style.css').read_text()}</style>")


def backend_answers():
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1)
        return True
    except OSError:
        return False


@st.cache_resource(show_spinner="Starting InsightDeck...")
def start_backend():
    """Streamlit Community Cloud runs only this file, so start the backend from here. Once for all visitors."""
    if backend_answers():
        return None
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", "8000"],
                               cwd=HERE.parent)
    for _ in range(60):
        if backend_answers() or process.poll() is not None:
            break
        time.sleep(1)
    return process


if os.getenv("START_BACKEND", "").lower() == "true":  # run.py and Docker start the backend themselves
    backend = start_backend()
    if backend and backend.poll() is not None:  # it stopped, so try again
        start_backend.clear()
        start_backend()

auth.require_login()  # nothing below runs until the user signs in
if auth.configured() and not st.session_state.get("access"):
    load_access()

pages = st.navigation([
    st.Page("views/dashboard.py", title="Dashboard", icon="📈", default=True),
    st.Page("views/chat.py", title="AI Chat", icon="💬"),
    st.Page("views/reports.py", title="Reports", icon="📄"),
    st.Page("views/settings.py", title="Settings", icon="⚙️"),
    st.Page("views/about.py", title="About", icon="ℹ️"),
])
st.logo(str(HERE / "assets" / "logo.svg"), size="large")

# Open a shared link (?share=...)
token = st.query_params.get("share")
if token and st.session_state.get("token") != token:
    r = api("GET", f"/share/{token}")
    if r:
        body = r.json()
        set_dataset(body["dataset"], "Shared link", body["config"]["charts"], body["config"]["filters"])
        st.session_state.token = token

# The sidebar lives here, not inside a page, so choices survive switching pages.
with st.sidebar:
    st.subheader("Data")
    source = st.selectbox("Data source", ["Upload", "PostgreSQL", "MySQL", "Sample"], key="source_choice")
    if source == "Upload":
        f = st.file_uploader("CSV or Excel", type=["csv", "xlsx", "xls"])
        if f and st.button("Load file", type="primary"):
            r = api("POST", "/upload", files={"file": (f.name, f.getvalue())})
            if r:
                set_dataset(r.json(), f"File: {f.name}")
    elif source == "Sample":
        for label, name in (("Load sample sales", "sales.csv"),
                            ("Load sales with customers", "sales_customers.csv")):
            if st.button(label, type="primary"):
                r = api("POST", "/upload", files={"file": (name, (SAMPLES / name).read_bytes())})
                if r:
                    set_dataset(r.json(), f"Sample data: {name}")
    else:
        kind = source.lower()
        setting = "DATABASE_URL" if kind == "postgresql" else "MYSQL_URL"
        health = api("GET", "/api/health")
        ready = bool(health) and health.json()["databases"][kind]
        if ready:
            st.caption(f"Uses {setting} from .env.")
        else:
            st.caption(f"No shared {source} database is set up ({setting} in .env). Enter the details here.")
        by_hand = st.checkbox("Enter details by hand", value=not ready, key=f"by_hand_{kind}")
        if by_hand:
            conn = dict(kind=kind, host=st.text_input("Host", "localhost"),
                        port=st.number_input("Port", value=5432 if kind == "postgresql" else 3306, step=1),
                        database=st.text_input("Database"), user=st.text_input("User"),
                        password=st.text_input("Password", type="password"))
        # Remember which connection the table list came from, so it is not shown for another one.
        origin = (kind, by_hand)
        if st.button("Connect"):
            r = api("POST", "/db/tables", json=conn) if by_hand else api("GET", f"/db/{kind}/tables")
            names = r.json()["tables"] if r else []
            st.session_state.tables = (origin, names)
            if r and not names:
                st.info("Connected, but this database has no tables.")
        found_for, names = st.session_state.get("tables") or (None, [])
        if names and found_for == origin:
            table = st.selectbox("Table", names)
            if st.button("Load table", type="primary"):
                if by_hand:
                    r = api("POST", "/db/load", json={**conn, "table": table})
                else:
                    r = api("POST", f"/db/{kind}/load", json={"table": table})
                if r:
                    set_dataset(r.json(), f"{source}: {table}")

    ds = st.session_state.get("ds")
    if ds:
        st.subheader("Filters")
        preset = st.session_state.preset
        filters = {"values": {}}
        if ds["date_range"]:
            saved = preset.get("date") or {}
            cols = list(ds["date_range"])
            col = st.selectbox("Date column", cols, key="f_datecol",
                               index=cols.index(saved["column"]) if saved.get("column") in cols else 0)
            lo, hi = (date.fromisoformat(v) for v in ds["date_range"][col])
            same = saved.get("column") == col
            start = date.fromisoformat(saved["start"]) if same and saved.get("start") else lo
            end = date.fromisoformat(saved["end"]) if same and saved.get("end") else hi
            # Keep the chosen value while the user moves between pages.
            key = f"f_range_{col}"
            st.session_state[key] = st.session_state.get(key, (max(start, lo), min(end, hi)))
            picked = st.date_input("Date range", min_value=lo, max_value=hi, key=key)
            if len(picked) == 2 and tuple(picked) != (lo, hi):
                filters["date"] = {"column": col, "start": str(picked[0]), "end": str(picked[1])}
        for c in ds["categories"][:6]:
            key = f"f_{c}"
            st.session_state[key] = st.session_state.get(
                key, [v for v in preset.get("values", {}).get(c, []) if v in ds["values"][c]])
            chosen = st.multiselect(c, ds["values"][c], key=key)
            if chosen:
                filters["values"][c] = chosen
        st.session_state.filters = filters

    st.divider()
    st.caption(f"Signed in as {st.session_state.get('username')}")
    st.button("Log out", on_click=auth.logout)


def top_bar():
    """Current data source, row count, last loaded time, data health and the Pro badge."""
    ds = st.session_state.get("ds")
    if ds:
        rows = f"{ds['rows']:,}"
        source_name = st.session_state.source
        loaded = st.session_state.loaded_at.strftime("%d %b %Y, %H:%M")
    else:
        rows, source_name, loaded = "0", "No data loaded", "Never"
    if not ds:
        health, health_text = "red", "No data"
    elif ds["rows"] < 10:
        health, health_text = "yellow", "Fewer than 10 rows"
    else:
        health, health_text = "green", "Good"
    items = [("Data source", source_name), ("Rows", rows), ("Last loaded", loaded)]
    # html.escape stops a strange file name from being treated as HTML.
    st.html('<div class="topbar">' + "".join(
        f"<div><small>{k}</small><b>{html.escape(v)}</b></div>" for k, v in items)
        + f'<div><small>Data health</small><b><span class="dot {health}"></span>{health_text}</b></div>'
        + '<span class="pro">PRO</span></div>')


top_bar()
pages.run()
