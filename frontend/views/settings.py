"""Page 4: subscription, theme, Claude API key and password."""
import streamlit as st
from streamlit import config

import auth
import billing

st.title("Settings")

if auth.configured():
    billing.show()

st.subheader("Appearance")
current = config.get_option("theme.base")
choice = st.radio("Theme", ["Dark", "Light"], index=0 if current == "dark" else 1, horizontal=True)
if choice.lower() != current:
    # Applies to the whole app server, which is fine for a one-person local app.
    config.set_option("theme.base", choice.lower())
    st.rerun()

st.subheader("Claude API key")
if (st.session_state.get("access") or {"ai": True})["ai"] is False:
    st.caption("AI is part of the Pro and Team plans. A key set here is used once you upgrade.")
with st.form("key_form", clear_on_submit=True):
    typed = st.text_input("API key", type="password", placeholder="sk-ant-...")
    if st.form_submit_button("Use this key") and typed.strip():
        st.session_state.api_key = typed.strip()
if st.session_state.get("api_key"):
    st.success("A key is set for this session. It is not saved to disk.")
    if st.button("Remove key"):
        del st.session_state.api_key
        st.rerun()
else:
    st.caption("Without a key, the app uses built-in calculations. API use is billed by Anthropic.")

if auth.has_password():
    st.subheader("Change password")
    with st.form("password_form", clear_on_submit=True):
        current_password = st.text_input("Current password", type="password")
        new_password = st.text_input("New password", type="password", help="At least 8 characters.")
        if st.form_submit_button("Change password"):
            if len(new_password) < 8:
                st.error("Use a password with at least 8 characters.")
            else:
                try:
                    auth.change_password(current_password, new_password)
                    st.success("Password changed.")
                except (auth.AuthError, ConnectionError) as exc:
                    st.error(str(exc))
