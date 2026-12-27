"""Page 2: ask questions in plain English."""
import streamlit as st

from common import ai_hint, ai_ready, api, figure, require_data, show_check, view

st.title("AI Chat")
ds = require_data()
# Example built from the columns in the loaded data
example = f"monthly {ds['measures'][0] if ds['measures'] else 'rows'} by " \
          f"{ds['categories'][0] if ds['categories'] else 'month'}"

if not ai_ready():
    st.caption(f"Basic mode: use your column names, like '{example}'. "
               f"{ai_hint()} for freer wording.")

question = st.chat_input(f"Show {example}")
if question:
    r = api("POST", f"/datasets/{ds['id']}/ask", json={**view(), "question": question})
    if r:
        st.session_state.chat.append({"question": question, **r.json()})

if not st.session_state.chat:
    st.info("Ask a question about your data. Each answer comes with a chart.")

# The history stays until new data is loaded.
for i, turn in enumerate(st.session_state.chat):
    with st.chat_message("user"):
        st.write(turn["question"])
    with st.chat_message("assistant"):
        st.write(turn["answer"])
        show_check(turn.get("verification"), turn.get("note"),
                   "Check that the calculation below matches what you meant to ask.")
        fig = figure(turn["spec"], turn["table"])
        if fig:
            st.plotly_chart(fig, key=f"answer_{i}")
        if st.button("Pin to dashboard", key=f"pin_{i}", help="Pinned charts use the sidebar filters."):
            st.session_state.charts.append({k: v for k, v in turn["spec"].items() if k != "filters"})
            st.toast("Added to the dashboard.")
