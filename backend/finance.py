"""The six financial tools on the Dashboard. Each returns plain JSON data; frontend/finance_tabs.py draws it.

A tool raises ValueError with a readable reason when the data or the inputs cannot support it.
"""
import math
import re

import pandas as pd
from pydantic import BaseModel, Field

from .analysis import default_agg, ranked_measures
from .analytics import monthly_revenue, need, records
from .data import column_types

ROLES = ["date", "revenue", "cogs", "opex", "profit", "inflow", "outflow", "budget", "actual"]
LABELS = {"cogs": "COGS", "opex": "Operating expenses", "outflow": "Outflow"}

# Name patterns, best match first.
NAMES = {
    "cogs": [r"^cogs$|cost[ _-]?of[ _-]?(goods|sales)", r"^(total|product|direct)?[ _-]?costs?$"],
    "opex": [r"^op[ _-]?ex$|operating[ _-]?(expense|cost)", r"^(total[ _-]?)?(expenses?|overheads?)$"],
    "profit": [r"^net[ _-]?(profit|income)$", r"^(total[ _-]?)?profit$"],
    "inflow": [r"^(cash[ _-]?)?inflows?$|^cash[ _-]?in$", r"^(receipts|collections)$"],
    "outflow": [r"^(cash[ _-]?)?outflows?$|^cash[ _-]?out$", r"^(payments|disbursements)$"],
    "budget": [r"^budget", r"budget|^target|^planned"],
    "actual": [r"^actuals?$", r"^actual|actuals?$"],
}
REVENUE = r"revenue|sales|amount|turnover|income"
SCENARIOS = {"optimistic": 1.2, "base": 1.0, "pessimistic": 0.8}


class Inputs(BaseModel):
    """What the user types on the financial tabs. Rates are percentages."""
    model_config = {"allow_inf_nan": False}
    opening_balance: float = 0
    fixed_costs: float = Field(100_000, ge=0)
    variable_cost: float = Field(60, ge=0)
    price: float = Field(100, ge=0)
    growth: float = Field(2, ge=-100, le=100)          # a month, for the scenarios
    discount: float = Field(12, gt=0, le=100)
    yearly_growth: float = Field(5, ge=-100, le=100)   # for the DCF
    terminal_growth: float = Field(2, ge=-50, le=50)


def find_columns(df, chosen=None):
    """Decide which column plays each role. The user's choices win over guesses."""
    dates, measures, _ = column_types(df)
    totals = [m for m in ranked_measures(measures) if default_agg(m) == "sum"]
    found = {role: next((c for p in patterns for c in totals if re.search(p, c, re.I)), None)
             for role, patterns in NAMES.items()}
    # "cost_of_sales" and "budget_revenue" contain revenue words, so skip columns with another role.
    taken = {c for role, c in found.items() if role != "actual"}
    found["date"] = dates[0] if dates else None
    found["revenue"] = next((c for c in totals if c not in taken and re.search(REVENUE, c, re.I)), None)
    for role, col in (chosen or {}).items():
        if role not in ROLES:
            raise ValueError(f"Unknown role: {role}")
        if not col:
            continue
        if col not in df.columns:
            raise ValueError(f"Unknown column: {col}")
        if col not in (dates if role == "date" else measures):
            raise ValueError(f"{col} is not a {'date' if role == 'date' else 'number'} column.")
        found[role] = col
    return found


def by_month(df, cols, *roles):
    """Monthly totals, one column for each role. Months without rows count as 0."""
    need(cols, "date")
    rows = df.dropna(subset=[cols["date"]])
    if rows.empty:
        raise ValueError("No rows with a date for these filters.")
    month = rows[cols["date"]].dt.to_period("M")
    t = pd.DataFrame({role: rows[cols[role]].groupby(month).sum().astype(float) for role in roles})
    return t.reindex(pd.period_range(t.index.min(), t.index.max(), freq="M"), fill_value=0.0)


def costs_as_positive(t, *roles):
    """Some ledgers store money going out as negative numbers."""
    notes = []
    for role in roles:
        if role in t and t[role].sum() < 0:
            t[role] = -t[role]
            notes.append(f"{LABELS[role]}: the numbers are negative in your data, so their sign is switched.")
    return notes


def statement(df, cols):
    """Monthly profit and loss lines, plus notes. A line the data cannot support is left empty."""
    need(cols, "date", "revenue")
    has = [r for r in ("cogs", "opex", "profit") if cols.get(r)]
    if not has or has == ["opex"]:
        raise ValueError("Profit needs a COGS column or a profit column next to revenue. "
                         "If your data has one, pick it under 'Columns used'.")
    t = by_month(df, cols, "revenue", *has)
    notes = costs_as_positive(t, "cogs", "opex")
    empty = pd.Series(float("nan"), index=t.index)
    revenue, cogs, opex, profit = (t.get(r, empty) for r in ("revenue", "cogs", "opex", "profit"))
    if "cogs" in has and "opex" in has:
        net = revenue - cogs - opex
        if "profit" in has and abs(net.sum() - profit.sum()) > 0.01 * abs(revenue.sum()):
            notes.append(f"Net profit is revenue - COGS - operating expenses. It differs from your "
                         f"'{cols['profit']}' column, which is not used.")
    elif "cogs" in has and "profit" in has:
        opex, net = revenue - cogs - profit, profit
        notes.append(f"Operating expenses are worked out as revenue - COGS - '{cols['profit']}'.")
        if abs(opex.sum()) < 0.005 * abs(revenue.sum()):
            notes.append(f"They come to almost nothing, so '{cols['profit']}' may be gross profit, not net.")
    elif "opex" in has:
        cogs, net = revenue - opex - profit, profit
        notes.append(f"COGS is worked out as revenue - operating expenses - '{cols['profit']}'.")
    elif "profit" in has:
        net = profit
        notes.append(f"There is no COGS or operating expenses column, so only total costs "
                     f"(revenue - '{cols['profit']}') can be shown. '{cols['profit']}' is taken as net profit.")
    else:
        net = empty
        notes.append("Net profit needs an operating expenses column too, so only gross profit is shown.")
    return pd.DataFrame({"revenue": revenue, "cogs": cogs, "gross_profit": revenue - cogs, "opex": opex,
                         "total_costs": revenue - net, "net_profit": net}), notes


def with_month(t):
    return records(t.rename_axis("month").reset_index().assign(month=t.index.start_time))


# 1. Profit and loss
def profit_and_loss(df, cols, inputs):
    t, notes = statement(df, cols)
    lines = [c for c in t if t[c].notna().any()]
    return {"lines": lines, "monthly": with_month(t[lines]), "cumulative": with_month(t[lines].cumsum()),
            "totals": {c: float(t[c].sum()) for c in lines}, "notes": notes}


# 2. Cash flow
def cash_flow(df, cols, inputs):
    if cols.get("inflow") and cols.get("outflow"):
        t = by_month(df, cols, "inflow", "outflow")
        notes = costs_as_positive(t, "outflow")
    else:
        try:
            s, _ = statement(df, cols)
        except ValueError:
            s = None
        if s is None or s["net_profit"].isna().all():
            raise ValueError("Cash flow needs an inflow and an outflow column, or revenue and profit to estimate "
                             "them from. If your data has them, pick them under 'Columns used'.")
        t = pd.DataFrame({"inflow": s["revenue"], "outflow": s["total_costs"]})
        notes = ["Your data has no inflow and outflow columns. This is an estimate that counts revenue as cash in "
                 "and total costs as cash out in the same month. Real payments often arrive later."]
    t["net"] = t["inflow"] - t["outflow"]
    t["balance"] = inputs.opening_balance + t["net"].cumsum()
    below = t.index[t["balance"] < 0]
    if len(below):
        notes.append(f"The balance falls below zero in {below[0].strftime('%b %Y')}.")
    return {"rows": with_month(t), "ending_balance": float(t["balance"].iloc[-1]),
            "totals": {c: float(t[c].sum()) for c in ("inflow", "outflow", "net")}, "notes": notes}


# 3. Break-even
def break_even(df, cols, inputs):
    fixed, variable, price = inputs.fixed_costs, inputs.variable_cost, inputs.price
    margin = price - variable
    if margin <= 0:
        raise ValueError("The selling price must be higher than the variable cost per unit. "
                         "Otherwise every sale loses money and there is no break-even point.")
    exact = fixed / margin
    units = math.ceil(round(exact, 9))  # part of a unit cannot be sold
    end = max(2 * exact, 10)
    points = [end * i / 20 for i in range(21)]
    return {"quantity": exact, "units": units, "revenue": exact * price, "margin": margin,
            "rows": [{"quantity": q, "revenue": q * price, "total_cost": fixed + q * variable,
                      "fixed_costs": fixed} for q in points], "notes": []}


# 4. Budget vs actual
def budget_vs_actual(df, cols, inputs):
    need(cols, "budget", "actual")
    if cols.get("date"):
        t = by_month(df, cols, "budget", "actual")
        t.index = t.index.strftime("%b %Y")
    else:
        _, _, categories = column_types(df)
        if df.empty:
            raise ValueError("No rows match the current filters.")
        group = df[categories[0]].astype("string").fillna("(blank)") if categories else pd.Series("All", df.index)
        t = pd.DataFrame({r: df[cols[r]].groupby(group).sum().astype(float) for r in ("budget", "actual")})
    total = float(t["budget"].sum())
    if not total:
        raise ValueError("The budget adds up to 0, so a percentage cannot be worked out.")
    t["variance"] = t["actual"] - t["budget"]
    t["variance_pct"] = t["variance"] / t["budget"].abs().where(t["budget"] != 0) * 100
    # Shares of the whole budget add up, which each group's own percentage does not.
    t["contribution_pct"] = t["variance"] / abs(total) * 100
    return {"rows": records(t.rename_axis("group").reset_index()), "budget": total,
            "actual": float(t["actual"].sum()), "variance": float(t["variance"].sum()),
            "variance_pct": float(t["contribution_pct"].sum()), "notes": []}


# 5. Scenarios
def scenarios(df, cols, inputs, ahead=6):
    s, notes = monthly_revenue(df, cols)
    recent = s.tail(3)
    start = float(recent.mean())
    rate = 1 + inputs.growth / 100
    future = pd.period_range(s.index[-1] + 1, periods=ahead, freq="M")
    t = pd.DataFrame({name: [start * rate ** (i + 1) * factor for i in range(ahead)]
                      for name, factor in SCENARIOS.items()}, index=future)
    average = "the last month" if len(recent) == 1 else f"the average of the last {len(recent)} months"
    notes.append(f"Base starts from {average} ({start:,.0f}) and changes by {inputs.growth:+g}% a month. "
                 "Optimistic is 20% above Base and Pessimistic is 20% below it.")
    return {"history": with_month(s.tail(12).to_frame("revenue")), "rows": with_month(t), "start": start,
            "totals": {c: float(t[c].sum()) for c in t}, "notes": notes}


# 6. DCF valuation
def dcf(df, cols, inputs, years=5):
    need(cols, "date", "revenue")
    r, g, end = inputs.discount / 100, inputs.yearly_growth / 100, inputs.terminal_growth / 100
    if end >= r:
        raise ValueError("Growth after year 5 must be lower than the discount rate.")
    lines, _ = statement(df, cols)
    if lines["net_profit"].isna().all():
        raise ValueError("A valuation needs net profit: add a profit column, or both COGS and operating expenses.")
    full, notes = monthly_revenue(df, cols)  # leaves out unfinished months
    last = lines.loc[full.index].tail(12)
    scale = 12 / len(last)
    if len(last) < 12:
        notes.append(f"Only {len(last)} complete months are available, so they are scaled up to a year.")
    revenue, profit = float(last["revenue"].sum()) * scale, float(last["net_profit"].sum()) * scale
    rows = []
    for year in range(1, years + 1):
        cash, factor = profit * (1 + g) ** year, 1 / (1 + r) ** year
        rows.append({"year": year, "revenue": revenue * (1 + g) ** year, "cash_flow": cash,
                     "discount_factor": factor, "present_value": cash * factor})
    five = sum(row["present_value"] for row in rows)
    later = rows[-1]["cash_flow"] * (1 + end) / (r - end) * rows[-1]["discount_factor"]
    if profit <= 0:
        notes.append("The last 12 months made no profit, so this method gives no useful value.")
    notes.append("Net profit stands in for free cash flow. Tax, debt, investment and stock changes are not "
                 "included, so treat this as a rough guide, not a valuation to rely on.")
    return {"rows": rows, "base_revenue": revenue, "base_profit": profit, "five_year_value": five,
            "terminal_value": later, "total_value": five + later, "notes": notes}


TOOLS = {"pnl": profit_and_loss, "cash": cash_flow, "breakeven": break_even, "budget": budget_vs_actual,
         "scenarios": scenarios, "dcf": dcf}


def run_all(df, chosen=None, inputs=None):
    """Run every tool. One that cannot run returns {"error": reason} and does not stop the others."""
    cols = find_columns(df, chosen)
    result = {"columns": cols}
    for name, tool in TOOLS.items():
        try:
            result[name] = tool(df, cols, inputs or Inputs())
        except ValueError as exc:
            result[name] = {"error": str(exc)}
    return result
