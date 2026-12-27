"""Page 1: KPI cards, charts, insights, a data preview, the analytics tabs and the financial tabs."""
import pandas as pd
import streamlit as st

import finance_tabs
from analytics_tabs import TABS, column_choices, draw_all
from common import ai_hint, ai_ready, api, figure, require_data, show_check, view

st.title("Dashboard")
ds = require_data()

r = api("POST", f"/datasets/{ds['id']}/dashboard", json=view())
if not r:
    st.stop()
result = r.json()
st.caption(f"Showing {result['rows']:,} of {ds['rows']:,} rows")

# KPI cards
for col, card in zip(st.columns(len(result["kpis"])), result["kpis"]):
    col.metric(card["label"], card["value"], border=True)

chosen = column_choices(ds)
st.session_state.f_chosen_columns = chosen  # the PDF report uses the same columns
tab_charts, tab_insights, tab_data, *analytics_tabs = st.tabs(["Charts", "Insights", "Data", *TABS])

with tab_charts:
    grid = st.columns(2)  # two charts per row
    for i, chart in enumerate(result["charts"]):
        with grid[i % 2].container(border=True):
            fig = None if chart.get("error") else figure(chart["spec"], chart["data"])
            if fig:
                st.plotly_chart(fig, key=f"chart_{i}")
            else:
                st.warning(chart.get("error") or "No data for these filters.")
            if st.button("Remove", key=f"remove_{i}"):
                st.session_state.charts.pop(i)
                st.rerun()

    with st.expander("➕ Add a chart"):
        a, b, c = st.columns(3)
        ctype = a.selectbox("Chart type", ["bar", "line", "pie", "area", "heatmap"])
        x = b.selectbox("Group by", ds["categories"] + ds["dates"] or ds["columns"])
        y = c.selectbox("Value", ds["measures"] + ["(count rows)"])
        agg = a.selectbox("Calculation", ["sum", "mean", "max", "min", "count"])
        second = b.selectbox("Split by (needed for heatmap)", ["(none)"] + ds["categories"])
        grain = c.selectbox("Date grouping", ["day", "week", "month", "quarter", "year"], index=2)
        if st.button("Add chart", type="primary"):
            if ctype == "heatmap" and second in ("(none)", x):
                st.error("A heatmap needs a different column in 'Split by'.")
            else:
                st.session_state.charts.append({
                    "type": ctype, "x": x, "y": None if y == "(count rows)" else y, "agg": agg,
                    "color": None if second == "(none)" else second, "grain": grain})
                st.rerun()

with tab_insights:
    for note in result["insights"]:
        st.markdown(f"- {note}")
    if ai_ready():
        if st.button("Write AI summary"):
            s = api("POST", f"/datasets/{ds['id']}/summary", json=view())
            if s:
                body = s.json()
                st.write(body["summary"])
                show_check(body["verification"], body["note"])
    else:
        st.caption(f"{ai_hint()} for a written summary.")

with tab_data:
    st.caption("First 20 rows")
    st.dataframe(pd.DataFrame(ds["preview"]), hide_index=True)

analytics = api("POST", f"/datasets/{ds['id']}/analytics", json={**view(), "columns": chosen})
if analytics:
    draw_all(analytics_tabs, analytics.json())

st.header("Financial modeling")
fin_columns = finance_tabs.column_choices(ds, chosen)
fin_tabs = st.tabs(finance_tabs.TABS)
fin_inputs = finance_tabs.ask_inputs(fin_tabs)
finance = api("POST", f"/datasets/{ds['id']}/finance",
              json={**view(), "columns": fin_columns, "inputs": fin_inputs})
if finance:
    finance_tabs.draw_all(fin_tabs, finance.json())
