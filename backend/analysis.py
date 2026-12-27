"""KPIs, trends, anomalies, plain-English insights, chart data and the answer double-check."""
import math
import re

import pandas as pd

from .data import column_types

AVERAGE_WORDS = r"price|rate|percent|pct|%|score|(?<!ope)rating|age|margin|discount"
FREQ = {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}
AGGS = {"sum": "Total", "mean": "Average", "count": "Count of", "max": "Highest", "min": "Lowest"}


def default_agg(col: str) -> str:
    return "mean" if re.search(AVERAGE_WORDS, col, re.I) else "sum"


def ranked_measures(measures):
    """Money and volume columns first."""
    order = [r"revenue|sales|amount|turnover", r"profit|income", r"quantity|units|orders|qty", r"cost|expense"]
    return sorted(measures, key=lambda c: next((i for i, p in enumerate(order) if re.search(p, c, re.I)), 9))


def fmt(v) -> str:
    if v is None or pd.isna(v):
        return "n/a"
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= size:
            return f"{v / size:,.2f}{suffix}"
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"


def kpis(df):
    _, measures, _ = column_types(df)
    cards = [{"label": "Rows", "value": fmt(len(df))}]
    for m in ranked_measures(measures)[:3]:
        agg = default_agg(m)
        cards.append({"label": f"{AGGS[agg]} {m}", "value": fmt(df[m].agg(agg) if len(df) else None)})
    return cards


def aggregate(df, x, y=None, agg="sum", color=None, grain="month", top=None):
    """Return a small table with columns x, (color), value."""
    if x not in df.columns:
        raise ValueError(f"Unknown column: {x}")
    for c in (y, color):
        if c and c not in df.columns:
            raise ValueError(f"Unknown column: {c}")
    if agg not in AGGS:
        raise ValueError("Unknown calculation.")
    if not y:
        agg = "count"
    elif agg != "count" and not pd.api.types.is_numeric_dtype(df[y]):
        raise ValueError(f"{y} is not a number column.")
    work = pd.DataFrame({"x": df[x]})
    is_date = pd.api.types.is_datetime64_any_dtype(df[x])
    if is_date:
        work["x"] = df[x].dt.to_period(FREQ.get(grain, "M")).dt.start_time
    keys = ["x"]
    if color and color != x:
        work["color"] = df[color].astype(str)
        keys.append("color")
    work["value"] = df[y] if y else 1
    out = work.dropna(subset=["x"]).groupby(keys, as_index=False)["value"].agg(agg)
    if is_date:
        out = out.sort_values(keys)
    else:
        totals = out.groupby("x")["value"].sum().sort_values(ascending=False)
        if top:
            totals = totals.head(int(top))
        out = out[out["x"].isin(totals.index)]
        out = out.sort_values("value", ascending=False)
    return out.reset_index(drop=True)


def period_name(value, grain):
    """Readable label for a group. Dates become 'Jan 2025', 'Q1 2025' and so on."""
    if not isinstance(value, pd.Timestamp):
        return str(value)
    if grain == "year":
        return str(value.year)
    if grain == "quarter":
        return f"Q{value.quarter} {value.year}"
    return value.strftime("%b %Y" if grain == "month" else "%d %b %Y")


def show_number(ref, field, value):
    """How a number is written in an answer."""
    return f"{value:.1f}%" if field == "share" or ref == "CHANGE" else fmt(value)


def _row_labels(data, spec):
    """Name the group each raw row belongs to, without using aggregate()."""
    x, color = data[spec["x"]], spec.get("color")
    grain = spec.get("grain") if spec.get("grain") in FREQ else "month"
    if pd.api.types.is_datetime64_any_dtype(x):
        if grain == "week":  # weeks start on Monday
            x = x.dt.normalize() - pd.to_timedelta(x.dt.weekday, unit="D")
        labels = x.map(lambda v: period_name(v, grain), na_action="ignore")
    else:
        labels = x.map(str, na_action="ignore")
    if color and color != spec["x"]:
        labels = labels.where(labels.isna(), labels.astype(str) + " / " + data[color].astype(str))
    return labels


def verify_answer(answer, data, spec, claims, allowed_text=()):
    """Double-check a finished answer that rests on one calculation."""
    return verify_text(answer, [(data, spec, claims)], allowed_text)


def verify_text(answer, sources, allowed_text=()):
    """Double-check a finished text against the raw rows.

    sources: one (data, spec, claims) per calculation. data: the filtered rows.
    claims: the numbers the text says it uses, each with ref, label, field and raw_value.
    allowed_text: words that may contain digits.
    Every claim is worked out again from the rows, and every number written in the
    text must be one of those results. Returns status, numbers and problems.
    """
    numbers, problems, known = [], [], [str(t) for t in allowed_text]
    for data, spec, claims in sources:
        _check_claims(answer, data, spec, claims, numbers, problems, known)
    if not numbers:
        problems.append("The answer does not use any calculated number.")

    # Remove every known label and result. Any digit left over was not calculated by Pandas.
    pattern = "|".join(re.escape(t) for t in sorted(set(known), key=len, reverse=True) if t)
    rest = re.sub(rf"(?<![\w.,])(?:{pattern})(?![\w%])(?![.,]?\d)", " ", answer, flags=re.I) if pattern else answer
    for token in re.findall(r"\S*\d\S*", rest):
        problems.append(f"'{token}' is not a calculated number.")

    return {"status": "mismatch" if problems else "verified", "verified": not problems,
            "numbers": numbers, "problems": problems}


def _check_claims(answer, data, spec, claims, numbers, problems, known):
    """Recalculate one calculation's claims, adding to the three lists."""
    y = spec.get("y")
    agg = spec.get("agg", "sum") if y else "count"
    labels = _row_labels(data, spec)

    def work_out(rows):
        return float(rows[y].agg(agg)) if y else float(len(rows))

    def recalculate(ref, label, field):
        if ref == "MATCHING_ROWS":
            return float(len(data))
        if ref == "TOTAL":
            return work_out(data)
        if ref == "CHANGE":  # latest period against the one before it
            dates = data[spec["x"]]
            last = labels[dates.idxmax()]
            before = labels[dates.where(labels != last).idxmax()]
            old, new = work_out(data[labels == before]), work_out(data[labels == last])
            return (new - old) / abs(old) * 100
        value = work_out(data[labels == label])
        return value / work_out(data) * 100 if field == "share" else value

    known += [str(v) for v in labels.dropna().unique()]
    for claim in claims:
        ref, label, field = claim["ref"], claim["label"], claim["field"]
        actual = recalculate(ref, label, field)
        shown = show_number(ref, field, actual)
        written = re.search(rf"(?<![\w.,]){re.escape(shown)}(?![\w%])(?![.,]?\d)", answer)
        match = math.isclose(actual, claim["raw_value"], rel_tol=1e-9, abs_tol=1e-9) and bool(written)
        if not match:
            problems.append(f"{label} ({field}) should be {shown}.")
        known.append(shown)
        numbers.append({**claim, "recalculated": actual, "match": match})


def insights(df):
    dates, measures, categories = column_types(df)
    notes = []
    if df.empty:
        return ["No rows match the current filters."]
    main = ranked_measures(measures)[:3]
    for m in main:
        agg = default_agg(m)
        if dates:
            d = dates[0]
            monthly = df.dropna(subset=[d]).groupby(df[d].dt.to_period("M"))[m].agg(agg)
            # Leave out a last month that is clearly unfinished.
            last = df[d].max()
            if len(monthly) > 2 and pd.notna(last) and last.day < 25:
                notes.append(f"{monthly.index[-1]} looks incomplete, so it is left out of the {m} trend.")
                monthly = monthly.iloc[:-1]
            if len(monthly) >= 2:
                prev, cur = monthly.iloc[-2], monthly.iloc[-1]
                if prev:
                    change = (cur - prev) / abs(prev) * 100
                    word = "rose" if change > 0 else "fell" if change < 0 else "did not change"
                    notes.append(f"Trend: {m} {word} {abs(change):.1f}% in {monthly.index[-1]} "
                                 f"compared with {monthly.index[-2]} ({fmt(prev)} to {fmt(cur)}).")
                notes.append(f"Best month for {m}: {monthly.idxmax()} ({fmt(monthly.max())}). "
                             f"Weakest: {monthly.idxmin()} ({fmt(monthly.min())}).")
            if len(monthly) >= 6:
                med = monthly.median()
                mad = (monthly - med).abs().median()
                if mad:
                    for period, v in monthly[(0.6745 * (monthly - med).abs() / mad) > 3.5].items():
                        notes.append(f"Anomaly: {m} in {period} was unusually "
                                     f"{'high' if v > med else 'low'} at {fmt(v)} (typical {fmt(med)}).")
        if categories and agg == "sum" and (df[m].dropna() >= 0).all() and df[m].sum():
            c = categories[0]
            g = df.groupby(c)[m].sum().sort_values(ascending=False)
            notes.append(f"{g.index[0]} is the top {c} for {m}, with {g.iloc[0] / g.sum() * 100:.0f}% of the total.")
        q1, q3 = df[m].quantile([0.25, 0.75])
        if q3 > q1:
            odd = ((df[m] > q3 + 3 * (q3 - q1)) | (df[m] < q1 - 3 * (q3 - q1))).sum()
            if odd:
                notes.append(f"Check: {odd} rows have extreme {m} values.")
    missing = df.isna().mean()
    for col, share in missing[missing > 0.05].items():
        notes.append(f"Data quality: {share * 100:.0f}% of {col} is empty.")
    return notes or ["No clear patterns found. Add a date or number column for richer insights."]


def top_insights(df, count=3):
    """The first findings. Remarks about data quality come last, so they only fill gaps."""
    def is_remark(note):
        return note.startswith(("Check:", "Data quality:")) or "looks incomplete" in note
    return sorted(insights(df), key=is_remark)[:count]


def default_charts(df):
    dates, measures, categories = column_types(df)
    measures = ranked_measures(measures)
    y = measures[0] if measures else None
    agg = default_agg(y) if y else "count"
    charts = []
    if dates:
        charts.append({"type": "area", "x": dates[0], "y": y, "agg": agg, "grain": "month"})
    if categories:
        charts.append({"type": "bar", "x": categories[0], "y": y, "agg": agg})
    if len(categories) > 1:
        charts.append({"type": "pie" if agg == "sum" else "bar", "x": categories[1], "y": y, "agg": agg})
        charts.append({"type": "heatmap", "x": categories[0], "color": categories[1], "y": y, "agg": agg})
    return charts
