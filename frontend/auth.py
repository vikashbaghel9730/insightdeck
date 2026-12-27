"""Sign up and sign in with Supabase Auth: email and password, or Google.

Sign-in tokens stay on the server. The browser only gets a cookie with a random ID, so a page refresh does not
sign the user out. The IDs are kept in memory, so everyone signs in again after the app restarts.
"""
import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode

import httpx
import streamlit as st
from dotenv import load_dotenv

import landing

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

SESSION_COOKIE, FLOW_COOKIE = "insightdeck_session", "insightdeck_flow"
SESSION_SECONDS, FLOW_SECONDS = 24 * 3600, 3600


class AuthError(Exception):
    """A sign-in problem. The message is safe to show."""


def app_url():
    # Render.com sets RENDER_EXTERNAL_URL to the public address.
    return (os.getenv("APP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8501").rstrip("/")


def setting(name):
    return os.getenv(name, "").strip()


def configured():
    return bool(setting("SUPABASE_URL") and setting("SUPABASE_ANON_KEY"))


@st.cache_resource
def store():
    """Shared by everyone using this server."""
    return {"sessions": {}, "flows": {}}


def prune(entries, seconds):
    for key, entry in list(entries.items()):
        if entry["started"] < time.time() - seconds:
            entries.pop(key, None)


def supabase(method, path, token=None, **kwargs):
    headers = {"apikey": setting("SUPABASE_ANON_KEY")}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = httpx.request(method, f"{setting('SUPABASE_URL').rstrip('/')}/auth/v1/{path}",
                          headers=headers, timeout=20, **kwargs)
        body = r.json() if r.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        raise ConnectionError("The sign-in service did not answer. Try again in a moment.") from exc
    if r.status_code >= 500:
        raise ConnectionError("The sign-in service has a problem. Try again in a moment.")
    if r.is_error:
        raise AuthError(body.get("msg") or body.get("error_description") or "Sign-in failed.")
    return body


def read_cookie(name):
    return st.context.cookies.get(name)


def write_cookie(name, value, seconds):
    """Both parts are made by this file, never typed by a user."""
    cookie = json.dumps(f"{name}={value}; path=/; max-age={seconds}; SameSite=Lax")
    st.html(f"<script>document.cookie = {cookie} + (location.protocol === 'https:' ? '; Secure' : '');</script>",
            unsafe_allow_javascript=True)


def keep_tokens(session, body):
    session.update(access_token=body["access_token"], refresh_token=body["refresh_token"],
                   expires_at=time.time() + body.get("expires_in", 3600))


def begin_session(body):
    sessions = store()["sessions"]
    prune(sessions, SESSION_SECONDS)
    session = {"started": time.time(), "user": body["user"], "lock": Lock()}
    keep_tokens(session, body)
    sid = secrets.token_urlsafe(32)
    sessions[sid] = session
    for key in ("flow_id", "show_login"):
        st.session_state.pop(key, None)
    st.session_state.sid = sid


def current_session():
    session = store()["sessions"].get(st.session_state.get("sid"))
    return session if session and session["started"] > time.time() - SESSION_SECONDS else None


def access_token():
    """The token that proves to the backend who is asking. Renewed shortly before it runs out."""
    session = current_session()
    if not session:
        return None
    with session["lock"]:  # two tabs share a session, and a renewal token works only once
        if session["expires_at"] < time.time() + 60:
            try:
                keep_tokens(session, supabase("POST", "token", params={"grant_type": "refresh_token"},
                                              json={"refresh_token": session["refresh_token"]}))
            except AuthError:  # signed out elsewhere, or the account is gone
                store()["sessions"].pop(st.session_state.sid, None)
                return None
            except ConnectionError:
                pass  # the old token may still have a few seconds left
        return session["access_token"]


def logout():
    """Forget the session on the server, and all loaded data and keys in this browser tab."""
    session = store()["sessions"].pop(st.session_state.get("sid"), None)
    st.session_state.clear()
    if session:
        try:
            supabase("POST", "logout", token=session["access_token"], params={"scope": "local"})
        except (AuthError, ConnectionError):
            pass  # the cookie is already useless


def change_password(current, new):
    session = current_session()
    supabase("POST", "token", params={"grant_type": "password"},
             json={"email": session["user"]["email"], "password": current})
    supabase("PUT", "user", token=access_token(), json={"password": new})


def has_password():
    session = current_session()
    return bool(session) and "email" in (session["user"].get("app_metadata") or {}).get("providers", [])


def google_link():
    """Address that starts Google sign-in.

    The secret half of the request (the verifier) stays here, tied to a cookie in this browser. A sign-in link
    made by somebody else therefore does not work in it.
    """
    flows = store()["flows"]
    flow = st.session_state.get("flow_id")
    if flow not in flows:
        prune(flows, FLOW_SECONDS)
        flow = st.session_state.flow_id = secrets.token_urlsafe(24)
        flows[flow] = {"started": time.time(), "verifier": secrets.token_urlsafe(48),
                       "share": st.query_params.get("share")}
    write_cookie(FLOW_COOKIE, flow, FLOW_SECONDS)
    digest = hashlib.sha256(flows[flow]["verifier"].encode()).digest()
    return f"{setting('SUPABASE_URL').rstrip('/')}/auth/v1/authorize?" + urlencode({
        "provider": "google", "redirect_to": app_url(), "code_challenge_method": "s256",
        "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("=")})


def finish_google():
    """Google sends the browser back with ?code=... Swap it for a session."""
    code = st.query_params.get("code")
    failed = "error_description" in st.query_params or "error" in st.query_params
    if not code and not failed:
        return
    flow = store()["flows"].pop(read_cookie(FLOW_COOKIE), None)
    for key in ("code", "error", "error_code", "error_description"):
        st.query_params.pop(key, None)
    st.session_state.show_login = True
    if not code or not flow:
        st.session_state.login_error = "Google sign-in did not finish. Please try again."
        return
    try:
        begin_session(supabase("POST", "token", params={"grant_type": "pkce"},
                               json={"auth_code": code, "code_verifier": flow["verifier"]}))
    except (AuthError, ConnectionError):
        st.session_state.login_error = "Google sign-in did not finish. Please try again."
        return
    if flow["share"]:
        st.query_params["share"] = flow["share"]


def sign_in_form():
    with st.form("sign_in"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary", width="stretch"):
            begin_session(supabase("POST", "token", params={"grant_type": "password"},
                                   json={"email": email.strip(), "password": password}))
            st.rerun()


def sign_up_form():
    with st.form("sign_up"):
        email = st.text_input("Email", key="new_email")
        password = st.text_input("Password", type="password", key="new_password", help="At least 8 characters.")
        if st.form_submit_button("Create account", type="primary", width="stretch"):
            if len(password) < 8:
                raise AuthError("Use a password with at least 8 characters.")
            body = supabase("POST", "signup", params={"redirect_to": app_url()},
                            json={"email": email.strip(), "password": password})
            if body.get("access_token"):  # email confirmation is turned off in Supabase
                begin_session(body)
                st.rerun()
            st.success("Check your email and open the link in it. Then come back and sign in.")
    st.caption("Starts a 7-day free trial with 3 uploads. No card needed.")


def login_page():
    _, middle, _ = st.columns([1, 1.4, 1])
    with middle:
        st.image(str(Path(__file__).parent / "assets" / "logo.svg"), width=260)
        if st.session_state.get("login_error"):
            st.error(st.session_state.pop("login_error"))
        for tab, form in zip(st.tabs(["Sign in", "Sign up"]), (sign_in_form, sign_up_form)):
            with tab:
                try:
                    form()
                except (AuthError, ConnectionError) as exc:
                    st.error(str(exc))
        st.link_button("Continue with Google", google_link(), icon=":material/login:", width="stretch")
        st.caption("Google sign-in opens in a new tab.")


def require_login():
    """Show the landing page, then the sign-in page. Stops here until the user is signed in."""
    if not current_session():
        saved = read_cookie(SESSION_COOKIE)
        if saved in store()["sessions"]:
            st.session_state.sid = saved
        elif configured():
            finish_google()
    session = current_session()
    if session:
        st.session_state.username = session["user"].get("email", "")
        write_cookie(SESSION_COOKIE, st.session_state.sid,
                     int(session["started"] + SESSION_SECONDS - time.time()) // 3600 * 3600 + 3600)
        return
    # No sidebar or page links until the user has signed in.
    st.html('<style>[data-testid="stSidebar"], [data-testid="stExpandSidebarButton"] '
            '{display: none !important;}</style>')
    # Shared links go straight to the sign-in page.
    if not (st.session_state.get("show_login") or "share" in st.query_params):
        landing.show()
    elif not configured():
        st.error("Sign-in is not set up yet. Add SUPABASE_URL and SUPABASE_ANON_KEY to .env, then restart. "
                 "The README explains where to find them.")
    else:
        login_page()
    st.stop()
