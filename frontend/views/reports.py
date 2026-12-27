"""Page 3: one-page PDF report, full PDF, CSV export and share link."""
import streamlit as st

from common import APP_URL, api, require_data, view

st.title("Reports")
ds = require_data()
st.write("Reports use your current filters and dashboard charts.")

with st.container(border=True):
    st.subheader("One-page report")
    st.write("All KPIs, the top 3 insights and your first dashboard chart.")
    body = {**view(), "columns": st.session_state.get("f_chosen_columns", {})}
    if st.button("Generate PDF Report", type="primary"):
        r = api("POST", f"/datasets/{ds['id']}/report", json=body)
        st.session_state.report = (r.content, str(body)) if r else None
    report = st.session_state.get("report")
    if report and report[1] == str(body):
        st.download_button("Download report", report[0], "insightdeck_summary.pdf", "application/pdf")

pdf_col, csv_col, share_col = st.columns(3)

with pdf_col.container(border=True):
    st.subheader("Full PDF")
    st.caption("Every insight and every dashboard chart.")
    if st.button("Prepare PDF"):
        r = api("POST", f"/datasets/{ds['id']}/pdf", json=view())
        # Remember which filters and charts the file was made from.
        st.session_state.pdf = (r.content, str(view())) if r else None
    pdf = st.session_state.get("pdf")
    if pdf and pdf[1] == str(view()):
        st.download_button("Download PDF", pdf[0], "insightdeck_report.pdf", "application/pdf")

with csv_col.container(border=True):
    st.subheader("CSV data")
    if st.button("Prepare CSV"):
        r = api("POST", f"/datasets/{ds['id']}/csv", json=view())
        st.session_state.csv = (r.content, str(view())) if r else None
    csv = st.session_state.get("csv")
    if csv and csv[1] == str(view()):
        st.download_button("Download CSV", csv[0], "insightdeck_data.csv", "text/csv")

with share_col.container(border=True):
    st.subheader("Share link")
    if st.button("Create link"):
        r = api("POST", f"/datasets/{ds['id']}/share", json=view())
        if r:
            st.code(f"{APP_URL}/?share={r.json()['token']}", wrap_lines=True)
            st.caption("Opens only on this computer, after signing in." if "localhost" in APP_URL
                       else "Opens after signing in.")
