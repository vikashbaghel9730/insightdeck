"""Draws the Financial modeling section on the Dashboard. All maths is done in backend/finance.py."""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from analytics_tabs import by_month, colours, notes, show, table

TABS = ["P&L", "Cash Flow", "Break-even", "Budget vs Actual", "Scenarios", "DCF Valuation"]

# Series colours in a fixed, colour-blind-safe order. They follow the dark and light sets in analytics_tabs.py.
DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b"]
LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
NAMES = {"revenue": "Revenue", "cogs": "COGS", "gross_profit": "Gross profit", "opex": "Operating expenses",
         "total_costs": "Total costs", "net_profit": "Net profit"}
ROLES = {"date": "Date", "revenue": "Revenue", "cogs": "COGS", "opex": "Operating expenses", "profit": "Net profit",
         "inflow": "Cash inflow", "outflow": "Cash outflow", "budget": "Budget", "actual": "Actual"}


def series():
    return LIGHT if colours()["surface"] == "#ffffff" else DARK


def money(v):
    return f"{v:,.0f}"


def metrics(items):
    for col, (label, value) in zip(st.columns(len(items)), items):
        col.metric(label, value, border=True)


def line(fig, x, y, name, colour, **kwargs):
    fig.add_scatter(x=x, y=y, name=name, mode=kwargs.pop("mode", "lines+markers"), marker_size=8,
                    line=dict(color=colour, width=2, dash=kwargs.pop("dash", None)),
                    hovertemplate="%{y:,.0f}", **kwargs)


def zero_line(fig, c):
    fig.add_hline(y=0, line=dict(color=c["muted"], width=2))


def month_table(rows, names):
    t = by_month(rows)
    table(t.assign(month=t["month"].dt.strftime("%b %Y")).rename(columns=names).round(0))


def pnl_tab(r, c):
    metrics([(NAMES[k], money(v)) for k, v in r["totals"].items() if k != "total_costs" or "cogs" not in r["lines"]])
    period = st.radio("Show", ["Monthly", "Cumulative"], horizontal=True, key="fin_pnl_period")
    rows = r[period.lower()]
    t, colour = by_month(rows), series()
    costs = [k for k in ("cogs", "opex") if k in t] or ["total_costs"]
    fig = go.Figure()
    for key, shade in zip(["revenue", *costs], colour):
        fig.add_bar(x=t["month"], y=t[key], name=NAMES[key], marker=dict(color=shade, cornerradius=4),
                    hovertemplate="%{y:,.0f}")
    for key, shade in (("gross_profit", colour[3]), ("net_profit", colour[4])):
        if key in t:
            line(fig, t["month"], t[key], NAMES[key], shade)
    fig.update_layout(title=f"{period} profit and loss", barmode="group", bargap=0.25, bargroupgap=0.08,
                      hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "fin_pnl", 460)
    notes(r)
    month_table(rows, NAMES)


def cash_tab(r, c):
    metrics([("Inflow", money(r["totals"]["inflow"])), ("Outflow", money(r["totals"]["outflow"])),
             ("Net cash flow", money(r["totals"]["net"])), ("Ending balance", money(r["ending_balance"]))])
    t, colour = by_month(r["rows"]), series()
    fig = go.Figure()
    fig.add_scatter(x=t["month"], y=t["balance"], name="Ending balance", mode="lines", fill="tozeroy",
                    line=dict(color=colour[0], width=2), hovertemplate="%{y:,.0f}<extra></extra>")
    zero_line(fig, c)
    fig.update_layout(title="Ending balance", hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "fin_balance", 340)
    # The balance adds up over time and dwarfs one month, so monthly flows get their own chart.
    fig = go.Figure()
    for key, name, shade in (("inflow", "Inflow", colour[0]), ("outflow", "Outflow", colour[1]),
                             ("net", "Net cash flow", colour[2])):
        fig.add_scatter(x=t["month"], y=t[key], name=name, mode="lines", fill="tozeroy" if key == "net" else None,
                        line=dict(color=shade, width=2), hovertemplate="%{y:,.0f}")
    zero_line(fig, c)
    fig.update_layout(title="Cash in and out each month", hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "fin_flows", 340)
    notes(r)
    month_table(r["rows"], {"inflow": "Inflow", "outflow": "Outflow", "net": "Net cash flow",
                            "balance": "Ending balance"})


def breakeven_tab(r, c):
    metrics([("Break-even quantity", f"{r['units']:,} units"), ("Break-even revenue", money(r["revenue"])),
             ("Earned per unit", f"{r['margin']:,.2f}")])
    t, colour = pd.DataFrame(r["rows"]), series()
    fig = go.Figure()
    line(fig, t["quantity"], t["revenue"], "Revenue", colour[0], mode="lines")
    line(fig, t["quantity"], t["total_cost"], "Total cost", colour[1], mode="lines")
    line(fig, t["quantity"], t["fixed_costs"], "Fixed costs", c["muted"], mode="lines", dash="dash")
    fig.add_scatter(x=[r["quantity"]], y=[r["revenue"]], name="Break-even", mode="markers+text",
                    text=[f"{r['units']:,} units"], textposition="top left",
                    marker=dict(color=colour[2], size=13, symbol="diamond", line=dict(width=2, color=c["surface"])),
                    hovertemplate="%{y:,.0f}")
    fig.update_layout(title="Where revenue covers all costs", hovermode="x unified")
    fig.update_xaxes(title="Units sold", hoverformat=",.0f")
    show(fig, "fin_breakeven")
    st.caption("Left of the crossing you lose money, right of it you make a profit. "
               "The quantity is rounded up to a whole unit; the revenue is for the exact crossing.")
    table(t.rename(columns={"quantity": "Units", "revenue": "Revenue", "total_cost": "Total cost",
                            "fixed_costs": "Fixed costs"}).round(0))


def budget_tab(r, c):
    metrics([("Budget", money(r["budget"])), ("Actual", money(r["actual"])),
             ("Variance", f"{r['variance']:+,.0f}"), ("Variance %", f"{r['variance_pct']:+.1f}%")])
    t, colour = pd.DataFrame(r["rows"]), series()
    own = ["n/a" if pd.isna(v) else f"{v:+.1f}%" for v in t["variance_pct"]]
    fig = go.Figure(go.Waterfall(
        x=[*t["group"], "Total"], y=[*t["contribution_pct"], 0], measure=["relative"] * len(t) + ["total"],
        text=[*(f"{v:+.1f}%" for v in t["contribution_pct"]), f"{r['variance_pct']:+.1f}%"],
        textposition="outside", cliponaxis=False,
        customdata=[*(f"{v:+,.0f} against its own budget ({p})" for v, p in zip(t["variance"], own)),
                    f"{r['variance']:+,.0f} in total"],
        increasing_marker_color=colour[0], decreasing_marker_color=c["red"], totals_marker_color=c["muted"],
        connector_line=dict(color=c["muted"], width=1), hovertemplate="%{x}: %{customdata}<extra></extra>"))
    fig.update_layout(title="Variance as % of the whole budget", showlegend=False, bargap=0.35)
    fig.update_yaxes(ticksuffix="%")
    fig.update_xaxes(type="category")
    show(fig, "fin_budget", 460)
    st.caption("Each bar is the difference between actual and budget, as a share of the whole budget, so the bars add "
               "up to the total. Blue is above budget and red is below. For costs, above budget is bad.")
    notes(r)
    table(t.rename(columns={"group": "Period or group", "budget": "Budget", "actual": "Actual",
                            "variance": "Variance", "variance_pct": "Variance %",
                            "contribution_pct": "% of whole budget"}).round(1))


def scenario_tab(r, c):
    metrics([(f"{k.capitalize()}, 6 months", money(v)) for k, v in r["totals"].items()])
    h, t, colour = by_month(r["history"]), by_month(r["rows"]), series()
    fig = go.Figure()
    line(fig, h["month"], h["revenue"], "Actual", c["muted"])
    for key, shade in (("optimistic", colour[2]), ("base", colour[0]), ("pessimistic", colour[1])):
        line(fig, t["month"], t[key], key.capitalize(), shade)
    fig.update_layout(title="Projected revenue for the next 6 months", hovermode="x unified")
    fig.update_xaxes(hoverformat="%b %Y")
    show(fig, "fin_scenarios")
    notes(r)
    month_table(r["rows"], {k: k.capitalize() for k in r["totals"]})


def dcf_tab(r, c):
    metrics([("Value of 5 years", money(r["five_year_value"])), ("Value after year 5", money(r["terminal_value"])),
             ("Total value", money(r["total_value"]))])
    t, colour = pd.DataFrame(r["rows"]), series()
    years = [f"Year {y}" for y in t["year"]]
    fig = go.Figure()
    line(fig, years, t["cash_flow"], "Projected profit", colour[0])
    line(fig, years, t["present_value"], "Worth today", colour[1])
    fig.update_layout(title="Projected profit and what it is worth today", hovermode="x unified")
    show(fig, "fin_dcf", 380)
    shown = t.assign(year=years).rename(columns={
        "year": "Year", "revenue": "Revenue", "cash_flow": "Projected profit", "discount_factor": "Discount factor",
        "present_value": "Worth today"})
    whole = {k: "{:,.0f}" for k in ("Revenue", "Projected profit", "Worth today")}
    st.dataframe(shown.style.format({**whole, "Discount factor": "{:.4f}"}), hide_index=True)
    st.caption(f"Starts from the last 12 complete months: revenue {money(r['base_revenue'])}, "
               f"profit {money(r['base_profit'])}.")
    notes(r)


DRAW = [("pnl", pnl_tab), ("cash", cash_tab), ("breakeven", breakeven_tab), ("budget", budget_tab),
        ("scenarios", scenario_tab), ("dcf", dcf_tab)]


def column_choices(ds, chosen):
    """Let the user correct the guessed columns. Date and revenue start from the analytics choices."""
    picked = {k: v for k, v in chosen.items() if k in ("date", "revenue")}
    with st.expander("Columns used by the financial tabs"):
        for i, (role, label) in enumerate(ROLES.items()):
            if i % 3 == 0:
                cols = st.columns(3)
            # The f_ prefix makes set_dataset() clear these when new data is loaded.
            pick = cols[i % 3].selectbox(label, ["Auto", *ds["dates" if role == "date" else "measures"]],
                                         key=f"f_fin_{role}")
            if pick != "Auto":
                picked[role] = pick
    return picked


def ask_inputs(tabs):
    """The boxes and sliders at the top of the tabs."""
    values = {}

    def number(col, name, label, default, **kwargs):
        values[name] = col.number_input(label, value=float(default), key=f"fin_{name}", **kwargs)

    number(tabs[1], "opening_balance", "Opening balance", 0, step=10_000.0)
    a, b, c = tabs[2].columns(3)
    number(a, "fixed_costs", "Fixed costs", 100_000, min_value=0.0, step=1_000.0)
    number(b, "variable_cost", "Variable cost per unit", 60, min_value=0.0)
    number(c, "price", "Selling price per unit", 100, min_value=0.0)
    values["growth"] = tabs[4].slider("Growth rate a month (%)", -20.0, 50.0, 2.0, 0.5, key="fin_growth")
    a, b, c = tabs[5].columns(3)
    number(a, "discount", "Discount rate (%)", 12, min_value=0.5, max_value=100.0, step=0.5)
    number(b, "yearly_growth", "Growth a year, years 1 to 5 (%)", 5, min_value=-100.0, max_value=100.0, step=0.5)
    number(c, "terminal_growth", "Growth after year 5 (%)", 2, min_value=-50.0, max_value=50.0, step=0.5)
    return values


def draw_all(tabs, result):
    c = colours()
    for tab, (name, draw) in zip(tabs, DRAW):
        with tab:
            if result[name].get("error"):
                st.info(result[name]["error"])
            else:
                draw(result[name], c)
