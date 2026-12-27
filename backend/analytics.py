"""The eight analytics tools on the Dashboard. Each takes filtered rows and returns plain JSON data.

A tool raises ValueError with a readable reason when the data cannot support it.
"""
import json
import re

import numpy as np
import pandas as pd

from .analysis import default_agg, fmt, ranked_measures
from .data import column_types

ROLES = ["date", "revenue", "customer", "order", "product", "channel"]
MAX_POINTS = 2000   # customers drawn on the RFM scatter plot
MAX_COHORTS = 24
MAX_CORR = 15

# Name patterns, best match first.
NAMES = {
    "customer": [r"^(customer|client|buyer|user|member)[ _-]?(id|no|code|number|key)$",
                 r"^(customer|client|buyer|user|member)[ _-]?(name|email|phone)$",
                 r"^(customer|client|buyer)s?$"],
    "order": [r"^(order|invoice|transaction|txn|bill|receipt)[ _-]?(id|no|number|code)$",
              r"^(order|invoice|transaction)$"],
    "product": [r"^(product|item)([ _-]?(name|title))?$", r"product|item|sku|article"],
    "channel": [r"^(sales[ _-]?)?channel$", r"channel|source|medium|platform"],
}
# Funnel stages that may exist as number columns, in order.
STAGES = [r"impressions?|views?", r"visits?|visitors?|sessions?|clicks?", r"leads?|sign[ _-]?ups?",
          r"add[ _-]?to[ _-]?carts?|carts?", r"checkouts?", r"orders?|purchases?|conversions?"]


def records(frame):
    return json.loads(frame.to_json(orient="records", date_format="iso"))


def find_columns(df, chosen=None):
    """Decide which column plays each role. The user's choices win over guesses."""
    dates, measures, _ = column_types(df)
    totals = [m for m in ranked_measures(measures) if default_agg(m) == "sum"]
    found = {"date": dates[0] if dates else None, "revenue": totals[0] if totals else None}
    for role, patterns in NAMES.items():
        # Measures such as "product_cost" are not names, so they are skipped.
        options = [c for c in df.columns if c not in dates and c not in measures]
        found[role] = next((c for p in patterns for c in options if re.search(p, c, re.I)), None)
    for role, col in (chosen or {}).items():
        if role not in ROLES:
            raise ValueError(f"Unknown role: {role}")
        if not col:
            continue
        if col not in df.columns:
            raise ValueError(f"Unknown column: {col}")
        if role == "date" and col not in dates:
            raise ValueError(f"{col} is not a date column.")
        if role == "revenue" and col not in measures:
            raise ValueError(f"{col} is not a number column.")
        found[role] = col
    return found


def need(cols, *roles):
    missing = [r for r in roles if not cols.get(r)]
    if missing:
        raise ValueError(f"This needs a {' and a '.join(missing)} column. "
                         "If your data has one, pick it under 'Columns used'.")


def monthly_revenue(df, cols):
    """Revenue per calendar month, plus notes. Unfinished first and last months are left out."""
    need(cols, "date", "revenue")
    d, m = cols["date"], cols["revenue"]
    rows = df.dropna(subset=[d, m])
    if rows.empty:
        raise ValueError("No rows with both a date and revenue for these filters.")
    s = rows.groupby(rows[d].dt.to_period("M"))[m].sum().astype(float)
    s = s.reindex(pd.period_range(s.index.min(), s.index.max(), freq="M"), fill_value=0.0)
    notes = []
    # Data stored once a month (always the 1st, say) is complete, so it is not trimmed.
    if rows[d].dt.day.nunique() > 1:
        if len(s) > 1 and rows[d].max().day < 25:
            notes.append(f"{s.index[-1].strftime('%b %Y')} looks incomplete, so it is left out.")
            s = s.iloc[:-1]
        if len(s) > 1 and rows[d].min().day > 7:
            notes.append(f"{s.index[0].strftime('%b %Y')} starts part-way through, so it is left out.")
            s = s.iloc[1:]
    return s, notes


def count_orders(df, cols):
    return int(df[cols["order"]].nunique()) if cols["order"] else len(df)


# 1. KPI cards
def kpi_cards(df, cols):
    if df.empty:
        raise ValueError("No rows match the current filters.")
    m, product = cols["revenue"], cols["product"]
    orders = count_orders(df, cols)
    revenue = float(df[m].sum()) if m else None
    order_note = f"Distinct {cols['order']}" if cols["order"] else "No order ID column, so each row is one order"

    growth, growth_note = None, "Needs two complete months"
    if m and cols["date"] and df.dropna(subset=[cols["date"], m]).shape[0]:
        s, _ = monthly_revenue(df, cols)
        if len(s) >= 2:
            growth_note = f"{s.index[-1].strftime('%b %Y')} vs {s.index[-2].strftime('%b %Y')}"
            if s.iloc[-2]:
                growth = float((s.iloc[-1] - s.iloc[-2]) / abs(s.iloc[-2]) * 100)
            else:
                growth_note += " (no revenue to compare with)"

    top, top_note = None, "No product column found"
    if product and m:
        by_product = df.groupby(df[product].astype("string"))[m].sum().sort_values(ascending=False)
        if len(by_product):
            top, top_note = str(by_product.index[0]), f"{fmt(by_product.iloc[0])} revenue"

    aov = revenue / orders if m and orders else None
    return {"cards": [
        {"label": "Revenue", "raw": revenue, "value": fmt(revenue), "note": f"Total {m}" if m else "No revenue column"},
        {"label": "Orders", "raw": orders, "value": fmt(orders), "note": order_note},
        {"label": "AOV", "raw": aov, "value": fmt(aov), "note": "Average order value: revenue / orders"},
        {"label": "MoM Growth", "raw": growth, "value": "n/a" if growth is None else f"{growth:+.1f}%",
         "note": growth_note},
        {"label": "Top Product", "raw": top, "value": top or "n/a", "note": top_note},
    ]}


# 2. Trend
def trend(df, cols):
    s, notes = monthly_revenue(df, cols)
    before = s.shift(12)
    table = pd.DataFrame({"month": s.index.start_time, "revenue": s.values,
                          "moving_avg": s.rolling(3).mean().values,
                          "yoy": ((s - before) / before.abs().where(before != 0) * 100).values})
    if len(s) < 13:
        notes.append("Year-over-year needs at least 13 months of data.")
    return {"rows": records(table), "notes": notes}


# 3. RFM
def score(values):
    """1 to 5 by rank. Equal values always get the same score."""
    return np.ceil((values.rank(pct=True) * 5).round(9)).clip(1, 5).astype(int)


def segment(r, f):
    if r >= 4:
        return "Champions" if f >= 4 else "Loyal" if f == 3 else "New or occasional"
    if r == 3:
        return "Loyal" if f >= 3 else "Needs attention"
    return "At risk" if f >= 3 else "Lost"


def rfm(df, cols):
    need(cols, "customer", "date", "revenue")
    c, d, m = cols["customer"], cols["date"], cols["revenue"]
    rows = df.dropna(subset=[c, d])
    if rows[c].nunique() < 5:
        raise ValueError("RFM needs at least 5 customers.")
    today = rows[d].max().normalize() + pd.Timedelta(days=1)
    g = rows.groupby(c)
    t = pd.DataFrame({"recency": (today - g[d].max().dt.normalize()).dt.days,
                      "frequency": g[cols["order"]].nunique() if cols["order"] else g.size(),
                      "monetary": g[m].sum().astype(float)})
    t["R"], t["F"], t["M"] = score(-t["recency"]), score(t["frequency"]), score(t["monetary"])
    t["score"] = t[["R", "F", "M"]].mean(axis=1).round(2)
    t["segment"] = [segment(r, f) for r, f in zip(t["R"], t["F"])]
    t = t.rename_axis("customer").reset_index()
    t["customer"] = t["customer"].astype(str)
    summary = (t.groupby("segment").agg(customers=("customer", "size"), revenue=("monetary", "sum"),
                                        avg_recency=("recency", "mean"), avg_frequency=("frequency", "mean"))
               .round(1).sort_values("customers", ascending=False).reset_index())
    notes = [f"Recency is counted in days up to {today:%d %b %Y}, the day after the last order in view."]
    points = t
    if len(t) > MAX_POINTS:
        points = t.sample(MAX_POINTS, random_state=0)
        notes.append(f"Showing a random {MAX_POINTS:,} of {len(t):,} customers. Segment totals use all of them.")
    return {"rows": records(points), "segments": records(summary), "customers": len(t), "notes": notes}


# 4. Cohort retention
def cohort(df, cols):
    need(cols, "customer", "date")
    c, d = cols["customer"], cols["date"]
    rows = df.dropna(subset=[c, d])
    if rows.empty:
        raise ValueError("No rows with both a customer and a date for these filters.")
    month = rows[d].dt.year * 12 + rows[d].dt.month - 1
    first = month.groupby(rows[c]).transform("min")
    active = pd.DataFrame({"cohort": first, "age": month - first, "customer": rows[c]}).drop_duplicates()
    counts = active.groupby(["cohort", "age"]).size().unstack(fill_value=0)
    counts = counts.reindex(columns=range(int(counts.columns.max()) + 1), fill_value=0)
    if counts.shape[1] < 2:
        raise ValueError("No customer has ordered in more than one month, so there is no retention to show.")
    notes = ["A customer's cohort is the month of their first order in view, so a date filter changes the cohorts."]
    if len(counts) > MAX_COHORTS:
        counts = counts.tail(MAX_COHORTS)
        notes.append(f"Showing the latest {MAX_COHORTS} cohorts.")
    if rows[d].max().day < 25 and rows[d].dt.day.nunique() > 1:
        notes.append(f"{rows[d].max():%b %Y} looks incomplete, so the last cell in each row may be low.")
    last = int(month.max())
    sizes = counts[0]
    # A month that has not happened yet is empty, not 0%.
    retention = [[round(float(n) / int(sizes[start]) * 100, 1) if start + age <= last else None
                  for age, n in counts.loc[start].items()] for start in counts.index]
    return {"cohorts": [f"{start // 12}-{start % 12 + 1:02d}" for start in counts.index],
            "sizes": [int(n) for n in sizes], "retention": retention, "notes": notes}


# 5. Funnel
def funnel(df, cols):
    need(cols, "channel")
    if df.empty:
        raise ValueError("No rows match the current filters.")
    channel = df[cols["channel"]].astype("string").fillna("(blank)").rename("channel")
    _, measures, _ = column_types(df)
    stages = []
    for pattern in STAGES:
        col = next((m for m in measures if m not in stages and
                    re.search(rf"(^|[ _-])({pattern})([ _-](count|total))?$", m, re.I)), None)
        if col:
            stages.append(col)
    if len(stages) >= 2:
        kind = "stages"
        table = df[stages].groupby(channel).sum().astype(float)
        notes = [f"Stages come from these columns: {', '.join(stages)}."]
    elif cols["customer"]:
        kind = "repeat"
        rows = df.dropna(subset=[cols["customer"]])
        g = rows.groupby([channel.loc[rows.index], rows[cols["customer"]]])
        per_customer = g[cols["order"]].nunique() if cols["order"] else g.size()
        table = pd.DataFrame({f"{n}+ order{'s' if n > 1 else ''}":
                              (per_customer >= n).groupby(level=0).sum().astype(float) for n in (1, 2, 3, 5)})
        notes = ["Your data has no visit or cart columns, so this is a repeat-purchase funnel: "
                 "customers who placed at least 1, 2, 3 and 5 orders in each channel."]
    else:
        raise ValueError("A funnel needs stage columns (such as visits, carts, orders) or a customer column. "
                         "Sales rows alone only show the final step.")
    table = table.sort_values(table.columns[0], ascending=False)
    out = []
    for name, values in table.iterrows():
        start, previous = values.iloc[0], None
        for stage, v in values.items():
            out.append({"channel": str(name), "stage": stage, "value": float(v),
                        "of_first": round(v / start * 100, 1) if start else None,
                        "of_previous": round(v / previous * 100, 1) if previous else None})
            previous = v
    return {"kind": kind, "rows": out, "notes": notes}


# 6. Forecast
def t_critical(n):
    """97.5% point of Student's t with n degrees of freedom (series expansion, good for n >= 4)."""
    z = 1.959964
    return (z + (z**3 + z) / (4 * n) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * n**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * n**3))


def forecast(df, cols, ahead=3):
    s, notes = monthly_revenue(df, cols)
    n = len(s)
    if n < 6:
        raise ValueError(f"A forecast needs at least 6 complete months. These filters leave {n}.")
    x, y = np.arange(n, dtype=float), s.to_numpy()
    sxx = ((x - x.mean()) ** 2).sum()
    slope = ((x - x.mean()) * (y - y.mean())).sum() / sxx
    intercept = y.mean() - slope * x.mean()
    left_over = ((y - intercept - slope * x) ** 2).sum()
    spread = np.sqrt(left_over / (n - 2))
    total = ((y - y.mean()) ** 2).sum()

    new_x = np.arange(n, n + ahead, dtype=float)
    mid = intercept + slope * new_x
    margin = t_critical(n - 2) * spread * np.sqrt(1 + 1 / n + (new_x - x.mean()) ** 2 / sxx)
    low, high = mid - margin, mid + margin
    if (y >= 0).all():  # revenue that was never negative is not forecast below zero
        mid, low, high = mid.clip(0), low.clip(0), high.clip(0)
    future = pd.period_range(s.index[-1] + 1, periods=ahead, freq="M")
    notes.append("The band is a 95% prediction interval. A straight line does not know about seasons, "
                 "so treat festive or holiday months with care.")
    return {"history": records(pd.DataFrame({"month": s.index.start_time, "revenue": y,
                                             "fitted": intercept + slope * x})),
            "forecast": records(pd.DataFrame({"month": future.start_time, "revenue": mid,
                                              "low": low, "high": high})),
            "slope": float(slope), "r2": float(1 - left_over / total) if total else None, "notes": notes}


# 7. Anomalies
def anomalies(df, cols, limit=2):
    monthly, notes = monthly_revenue(df, cols)
    d, m = cols["date"], cols["revenue"]
    rows = df.dropna(subset=[d, m])
    daily = rows.groupby(rows[d].dt.normalize())[m].sum().astype(float)

    def check(s, dates, extra):
        if len(s) < 6:
            return {"rows": [], "count": 0, "notes": extra + ["At least 6 periods are needed to judge what is normal."]}
        mean, sd = s.mean(), s.std()
        z = (s - mean) / sd if sd else s * 0.0
        table = pd.DataFrame({"period": dates, "revenue": s.values, "z": z.round(2).values,
                              "anomaly": (z.abs() > limit).values})
        return {"rows": records(table), "count": int(table["anomaly"].sum()), "mean": float(mean),
                "low": float(mean - limit * sd), "high": float(mean + limit * sd), "notes": extra}

    return {"limit": limit,
            "monthly": check(monthly, monthly.index.start_time, notes),
            "daily": check(daily, daily.index, ["Days without sales are skipped. Around 5% of ordinary days "
                                                "can pass a z-score of 2 by chance."])}


# 8. Correlation
def correlation(df, cols):
    _, measures, _ = column_types(df)
    usable = [m for m in ranked_measures(measures) if df[m].nunique() > 1]
    if len(usable) < 2 or len(df) < 3:
        raise ValueError("Correlation needs at least 2 number columns with varying values, and 3 rows.")
    notes = ["Pearson correlation: 1 = rise together, -1 = move opposite, 0 = no straight-line link. "
             "It does not show that one causes the other."]
    if len(usable) > MAX_CORR:
        notes.append(f"Showing {MAX_CORR} of {len(usable)} number columns.")
        usable = usable[:MAX_CORR]
    matrix = df[usable].astype(float).corr(min_periods=3)
    return {"columns": usable, "notes": notes,
            "matrix": [[None if pd.isna(v) else round(float(v), 3) for v in row] for row in matrix.to_numpy()]}


TOOLS = {"kpis": kpi_cards, "trend": trend, "rfm": rfm, "cohort": cohort, "funnel": funnel,
         "forecast": forecast, "anomalies": anomalies, "correlation": correlation}


def run_all(df, chosen=None):
    """Run every tool. One that cannot run returns {"error": reason} and does not stop the others."""
    cols = find_columns(df, chosen)
    result = {"columns": cols}
    for name, tool in TOOLS.items():
        try:
            result[name] = tool(df, cols)
        except ValueError as exc:
            result[name] = {"error": str(exc)}
    return result
