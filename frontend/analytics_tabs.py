"""Draws the eight analytics tabs on the Dashboard. All maths is done in backend/analytics.py."""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots
from streamlit import config

TABS = ["KPI Cards", "Trend", "RFM", "Cohorts", "Funnel", "Forecast", "Anomalies", "Correlation"]
MAX_FUNNELS = 6

# Colour-blind-safe colours, with separate steps for the dark and light themes.
DARK = {"blue": "#338ced", "orange": "#e76624", "red": "#dc3c3d", "band": "rgba(231,102,36,.22)",
        "muted": "#9c9c9c", "surface": "#0e1117",
        "ramp": ["#0e3d7e", "#1757ac", "#257de0", "#6aabf1", "#cce3fd"],
        "diverging": ["#eb6263", "#383838", "#338ced"]}
LIGHT = {"blue": "#257de0", "orange": "#f47230", "red": "#dc3c3d", "band": "rgba(244,114,48,.18)",
         "muted": "#666666", "surface": "#ffffff",
         "ramp": ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"],
         "diverging": ["#ec4647", "#efefef", "#257de0"]}


def colours():
    return LIGHT if config.get_option("theme.base") == "light" else DARK


def notes(result):
    for note in result.get("notes", []):
        st.caption(note)


def show(fig, key, height=420):
    # The title sits at the very top and the legend just above the plot, so they never overlap.
    fig.update_layout(height=height, margin=dict(t=80, b=10, l=10, r=10),
                      title=dict(yref="container", y=1, yanchor="top", pad=dict(t=10)),
                      legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0))
    st.plotly_chart(fig, key=key)


def table(rows, label="View as table"):
    with st.expander(label):
        st.dataframe(pd.DataFrame(rows), hide_index=True)


def by_month(rows, column="month"):
    t = pd.DataFrame(rows)
    t[column] = pd.to_datetime(t[column])
    return t


def kpi_tab(r, c):
    for col, card in zip(st.columns(len(r["cards"])), r["cards"]):
        with col:
            st.metric(card["label"], card["value"], border=True)
            st.caption(card["note"])


def trend_tab(r, c):
    t = by_month(r["rows"])
    fig = go.Figure()
    fig.add_scatter(x=t["month"], y=t["revenue"], name="Revenue", mode="lines+markers",
                    line=dict(color=c["blue"], width=2), marker_size=8,
                    hovertemplate="%{y:,.0f}")
    fig.add_scatter(x=t["month"], y=t["moving_avg"], name="3-month moving average", mode="lines",
                    line=dict(color=c["orange"], width=2), hovertemplate="%{y:,.0f}")
    fig.update_layout(title="Monthly revenue", hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "trend_line")
    # Percentages get their own chart, because two scales on one chart mislead.
    y = t.dropna(subset=["yoy"])
    if len(y):
        fig = go.Figure(go.Bar(x=y["month"], y=y["yoy"], hovertemplate="%{x|%b %Y}: %{y:+.1f}%<extra></extra>",
                               marker=dict(color=[c["blue"] if v >= 0 else c["red"] for v in y["yoy"]],
                                           cornerradius=4)))
        fig.update_layout(title="Change from the same month last year", bargap=0.35)
        fig.update_yaxes(ticksuffix="%")
        fig.update_xaxes(tickformat="%b %Y")
        show(fig, "trend_yoy", 300)
    notes(r)
    table(t.assign(month=t["month"].dt.strftime("%b %Y")).round(1))


def rfm_tab(r, c):
    t = pd.DataFrame(r["rows"])
    fig = go.Figure(go.Scatter(
        x=t["recency"], y=t["monetary"], mode="markers",
        customdata=t[["customer", "frequency", "R", "F", "M", "segment"]],
        marker=dict(size=10, color=t["score"], colorscale=c["ramp"], cmin=1, cmax=5,
                    line=dict(width=1, color=c["surface"]), colorbar=dict(title="Avg score")),
        hovertemplate="<b>%{customdata[0]}</b> (%{customdata[5]})<br>Last order %{x} days ago<br>"
                      "Spent %{y:,.0f} over %{customdata[1]} orders<br>"
                      "R %{customdata[2]}, F %{customdata[3]}, M %{customdata[4]}<extra></extra>"))
    fig.update_layout(title=f"{r['customers']:,} customers by recency and spend")
    fig.update_xaxes(title="Days since last order (left = more recent)")
    fig.update_yaxes(title="Total spend")
    left, right = st.columns([3, 2])
    with left:
        show(fig, "rfm_scatter", 460)
    with right:
        s = pd.DataFrame(r["segments"]).sort_values("customers")
        bars = go.Figure(go.Bar(x=s["customers"], y=s["segment"], orientation="h", text=s["customers"],
                                textposition="outside", cliponaxis=False,
                                marker=dict(color=c["blue"], cornerradius=4),
                                hovertemplate="%{y}: %{x} customers<extra></extra>"))
        bars.update_layout(title="Customers in each segment", bargap=0.4)
        show(bars, "rfm_segments", 460)
    st.caption("Each customer is scored 1 to 5 for Recency, Frequency and Monetary value. 5 is best. "
               "Segments use the R and F scores.")
    notes(r)
    table(r["segments"], "Segment table")
    table(r["rows"], "Customer scores")


def cohort_tab(r, c):
    ages = [f"M{i}" for i in range(len(r["retention"][0]))]
    names = [f"{name} ({size})" for name, size in zip(r["cohorts"], r["sizes"])]
    # Month 0 is always 100%, so the colour range is set by the later months.
    later = [v for row in r["retention"] for v in row[1:] if v is not None]
    fig = go.Figure(go.Heatmap(
        z=r["retention"], x=ages, y=names, colorscale=c["ramp"], zmin=0, zmax=max(later + [1]),
        texttemplate="%{z:.0f}" if len(ages) <= 25 else None, xgap=2, ygap=2, hoverongaps=False,
        colorbar=dict(ticksuffix="%"),
        hovertemplate="Cohort %{y}<br>%{x}: %{z:.1f}% ordered<extra></extra>"))
    fig.update_yaxes(autorange="reversed", type="category", title="First order (customers)")
    fig.update_xaxes(title="Months since first order", showgrid=False)
    fig.update_layout(title="% of each cohort that ordered again")
    show(fig, "cohort_heatmap", 140 + 28 * len(names))
    st.caption("M0 is the first month, always 100%. Colours are scaled to the later months.")
    notes(r)
    with st.expander("View as table"):
        st.dataframe(pd.DataFrame(r["retention"], index=names, columns=ages))


def funnel_tab(r, c):
    t = pd.DataFrame(r["rows"])
    channels = list(dict.fromkeys(t["channel"]))
    shown = channels[:MAX_FUNNELS]
    wide = min(3, len(shown))
    tall = -(-len(shown) // wide)
    fig = make_subplots(rows=tall, cols=wide, subplot_titles=shown, shared_yaxes=True,
                        horizontal_spacing=0.04, vertical_spacing=0.12)
    for i, name in enumerate(shown):
        part = t[t["channel"] == name]
        fig.add_trace(go.Funnel(y=part["stage"], x=part["value"], name=name, marker_color=c["blue"],
                                texttemplate="%{value:,.0f} (%{percentInitial:.0%})", textposition="auto",
                                connector=dict(visible=False),
                                hovertemplate="%{y}: %{x:,.0f}<br>%{percentInitial:.1%} of first stage<br>"
                                              "%{percentPrevious:.1%} of previous<extra></extra>"),
                      row=i // wide + 1, col=i % wide + 1)
    fig.update_layout(showlegend=False)
    show(fig, "funnel_chart", 90 + 270 * tall)
    if len(channels) > len(shown):
        st.caption(f"Charts show the {MAX_FUNNELS} largest of {len(channels)} channels. The table has all of them.")
    notes(r)
    table(t.rename(columns={"of_first": "% of first stage", "of_previous": "% of previous stage"}))


def forecast_tab(r, c):
    h, f = by_month(r["history"]), by_month(r["forecast"])
    for col, (_, row) in zip(st.columns(len(f)), f.iterrows()):
        with col:
            st.metric(f"{row['month']:%b %Y}", f"{row['revenue']:,.0f}", border=True)
            st.caption(f"Likely {row['low']:,.0f} to {row['high']:,.0f}")
    fig = go.Figure()
    fig.add_scatter(x=[*f["month"], *f["month"][::-1]], y=[*f["high"], *f["low"][::-1]], fill="toself",
                    fillcolor=c["band"], line=dict(width=0), mode="lines", name="95% band", hoverinfo="skip")
    fig.add_scatter(x=h["month"], y=h["revenue"], name="Actual", mode="lines+markers",
                    line=dict(color=c["blue"], width=2), marker_size=8, hovertemplate="%{y:,.0f}")
    fig.add_scatter(x=h["month"], y=h["fitted"], name="Straight-line fit", mode="lines",
                    line=dict(color=c["muted"], width=2), hovertemplate="%{y:,.0f}")
    fig.add_scatter(x=f["month"], y=f["revenue"], name="Forecast", mode="lines+markers",
                    line=dict(color=c["orange"], width=2, dash="dash"), marker_size=8,
                    customdata=f[["low", "high"]],
                    hovertemplate="%{y:,.0f} (%{customdata[0]:,.0f} to %{customdata[1]:,.0f})")
    fig.update_layout(title="Revenue and next 3 months", hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "forecast_chart")
    fit = "n/a" if r["r2"] is None else f"{r['r2'] * 100:.0f}%"
    st.caption(f"The line moves by {r['slope']:+,.0f} a month and explains {fit} of the month-to-month "
               "variation (R²). A low figure means a weak forecast.")
    notes(r)
    table(f.assign(month=f["month"].dt.strftime("%b %Y")).round(0))


def anomaly_tab(r, c):
    grain = st.radio("Check each", ["Month", "Day"], horizontal=True, key="anomaly_grain")
    part = r["monthly" if grain == "Month" else "daily"]
    if not part["rows"]:
        notes(part)
        return
    t = by_month(part["rows"], "period")
    odd = t[t["anomaly"]]
    fig = go.Figure()
    fig.add_hrect(y0=part["low"], y1=part["high"], fillcolor=c["muted"], opacity=0.12, line_width=0)
    fig.add_scatter(x=t["period"], y=t["revenue"], customdata=t[["z"]], name="Revenue",
                    mode="lines+markers" if grain == "Month" else "lines",
                    line=dict(color=c["blue"], width=2 if grain == "Month" else 1), marker_size=8,
                    hovertemplate="%{x|%d %b %Y}: %{y:,.0f} (z %{customdata[0]:.2f})<extra></extra>")
    fig.add_scatter(x=odd["period"], y=odd["revenue"], customdata=odd[["z"]], name="Anomaly", mode="markers",
                    marker=dict(color=c["red"], size=12 if grain == "Month" else 9, symbol="diamond",
                                line=dict(width=1, color=c["surface"])),
                    hovertemplate="<b>Anomaly</b> %{x|%d %b %Y}: %{y:,.0f} (z %{customdata[0]:.2f})<extra></extra>")
    fig.update_layout(title=f"{part['count']} of {len(t)} {grain.lower()}s are unusual")
    show(fig, "anomaly_chart")
    st.caption(f"Red marks are more than {r['limit']} standard deviations from the average. "
               "The shaded area is the normal range.")
    notes(part)
    if len(odd):
        shown = odd.assign(period=odd["period"].dt.strftime("%b %Y" if grain == "Month" else "%d %b %Y"),
                           direction=["High" if z > 0 else "Low" for z in odd["z"]])
        shown = shown[["period", "revenue", "z", "direction"]]
        st.dataframe(shown.style.set_properties(**{"background-color": "rgba(220,60,61,.25)"})
                     .format({"revenue": "{:,.0f}", "z": "{:+.2f}"}), hide_index=True)
    else:
        st.success("Nothing unusual found.")


def correlation_tab(r, c):
    names = r["columns"]
    fig = go.Figure(go.Heatmap(z=r["matrix"], x=names, y=names, colorscale=c["diverging"], zmin=-1, zmax=1,
                               texttemplate="%{z:.2f}", xgap=2, ygap=2,
                               hovertemplate="%{y} and %{x}: %{z:.2f}<extra></extra>"))
    fig.update_yaxes(autorange="reversed", type="category")
    fig.update_xaxes(type="category", showgrid=False)
    fig.update_layout(title="How the number columns move together")
    show(fig, "correlation_heatmap", max(380, 120 + 45 * len(names)))
    notes(r)
    with st.expander("View as table"):
        st.dataframe(pd.DataFrame(r["matrix"], index=names, columns=names))


DRAW = [("kpis", kpi_tab), ("trend", trend_tab), ("rfm", rfm_tab), ("cohort", cohort_tab),
        ("funnel", funnel_tab), ("forecast", forecast_tab), ("anomalies", anomaly_tab),
        ("correlation", correlation_tab)]


def column_choices(ds):
    """Let the user correct the guessed columns. Returns only the ones they changed."""
    options = {"date": ds["dates"], "revenue": ds["measures"], "customer": ds["columns"],
               "order": ds["columns"], "product": ds["columns"], "channel": ds["columns"]}
    chosen = {}
    with st.expander("Columns used by the analytics tabs"):
        for i, (col, (role, names)) in enumerate(zip(st.columns(3) * 2, options.items())):
            # The f_ prefix makes set_dataset() clear these when new data is loaded.
            pick = col.selectbox(role.capitalize(), ["Auto", *names], key=f"f_role_{role}")
            if pick != "Auto":
                chosen[role] = pick
    return chosen


def draw_all(tabs, result):
    c = colours()
    for tab, (name, draw) in zip(tabs, DRAW):
        with tab:
            if result[name].get("error"):
                st.info(result[name]["error"])
            else:
                draw(result[name], c)
