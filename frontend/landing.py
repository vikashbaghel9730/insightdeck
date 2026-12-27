"""Landing page, shown to visitors who are not signed in."""
from pathlib import Path

import streamlit as st

FEATURES = [
    (":material/monitoring:", "See what changed",
     "Load a spreadsheet or connect a database. KPIs, trends, forecasts and unusual months appear right away."),
    (":material/forum:", "Ask in plain English",
     "Type \"top 3 products by profit\" and get an answer with a chart. Every number is checked against your data."),
    (":material/picture_as_pdf:", "Share a clear report",
     "Turn the current view into a one-page PDF, export the rows as CSV, or send a link to a teammate."),
]


def show():
    st.image(str(Path(__file__).parent / "assets" / "logo.svg"), width=220)
    st.html('<div class="hero"><h1>AI-Powered Business Analytics</h1>'
            "<p>Turn your sales data into answers you can act on, without writing code.</p></div>")
    if st.button("Get Started", type="primary", icon=":material/arrow_forward:"):
        st.session_state.show_login = True
        st.rerun()
    st.write("")  # a little room above the cards
    for col, (icon, title, text) in zip(st.columns(3), FEATURES):
        with col.container(border=True, height="stretch"):
            st.markdown(f"### {icon} {title}")
            st.write(text)
