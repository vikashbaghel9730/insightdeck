"""Turn a question into a chart spec. The AI only returns a spec, never code."""
import json
import re

from . import llm
from .analysis import AGGS, aggregate, default_agg, fmt, ranked_measures
from .data import apply_filters, column_types

SYNONYMS = {"revenue": ["sales", "amount", "turnover"], "sales": ["revenue", "amount"],
            "profit": ["margin", "income"], "quantity": ["units", "qty"], "customer": ["client", "buyer"]}


def _find(question, columns):
    """Columns mentioned in the question, in the order they appear."""
    hits = []
    for col in columns:
        name = re.sub(r"[_\-]+", " ", col.lower())
        words = [name]
        for key, others in SYNONYMS.items():
            if re.search(rf"\b{key}s?\b", question) and any(o in name.split() for o in others):
                words.append(key)
        for w in words:
            m = re.search(rf"\b{re.escape(w)}(s|es)?\b", question)
            if m:
                hits.append((m.start(), col))
                break
    return [c for _, c in sorted(hits)]


def rule_spec(question, df):
    q = question.lower()
    dates, measures, categories = column_types(df)
    found_m = _find(q, measures)
    found_c = _find(q, categories)

    values = {}
    for c in categories:
        for v in df[c].dropna().astype(str).unique():
            if len(v) > 1 and re.search(rf"(?<!\w){re.escape(v.lower())}(?!\w)", q):
                values.setdefault(c, []).append(v)

    grain = next((g for g, pat in {"day": r"daily|by day|per day", "week": r"weekly|by week|per week",
                                   "month": r"month", "quarter": r"quarter",
                                   "year": r"yearly|annual|by year|per year"}.items() if re.search(pat, q)), None)
    over_time = bool(dates) and bool(grain or re.search(r"trend|over time", q))

    if not (found_m or found_c or over_time or values):
        raise ValueError("I could not match that to your columns. Try: "
                         f"'total {measures[0] if measures else 'rows'} by "
                         f"{categories[0] if categories else 'month'}'.")

    y = found_m[0] if found_m else (ranked_measures(measures)[0] if measures else None)
    agg = next((a for a, pat in {"mean": r"\b(average|avg|mean)\b", "count": r"how many|\bcount\b|number of",
                                 "max": r"\b(max|maximum)\b", "min": r"\b(min|minimum)\b",
                                 "sum": r"\b(total|sum)\b"}.items() if re.search(pat, q)),
               default_agg(y) if y else "count")
    if agg == "count" and not found_m:
        y = None

    if over_time:
        x, color, kind = dates[0], (found_c[0] if found_c else None), "line"
    else:
        x = found_c[0] if found_c else (next(iter(values), None) or (categories[0] if categories else
                                                                       dates[0] if dates else None))
        color = found_c[1] if len(found_c) > 1 else None
        kind = "bar"
    if x is None:
        raise ValueError("There is no column to group by.")
    wanted = re.search(r"\b(pie|line|area|heatmap|bar)\b", q)
    if wanted:
        kind = wanted.group(1)

    filters = {"values": values}
    year = re.search(r"\b(19|20)\d{2}\b", q)
    if year and dates:
        filters["date"] = {"column": dates[0], "start": f"{year[0]}-01-01", "end": f"{year[0]}-12-31"}
    top = re.search(r"\b(top|bottom)\s+(\d+)", q)
    if top and top[1] == "bottom":
        raise ValueError("Bottom-N questions need the Claude key or a different wording. Try 'top 5'.")
    return {"type": kind, "x": x, "y": y, "agg": agg, "color": color, "grain": grain or "month",
            "top": int(top[2]) if top else None, "filters": filters}


def llm_spec(question, df):
    dates, measures, categories = column_types(df)
    schema = {"date_columns": dates, "number_columns": measures,
              "category_columns": {c: df[c].dropna().astype(str).unique()[:20].tolist() for c in categories}}
    system = ("Convert the question into one JSON object with keys: type (bar|line|pie|area|heatmap), x, "
              "y (number column or null), agg (sum|mean|count|max|min), color (column or null; required for "
              "heatmap), grain (day|week|month|quarter|year), top (integer or null), filters "
              '({"values": {column: [values]}, "date": {"column","start","end"} or null}). '
              "Use only listed columns. If the data cannot answer it, return {\"error\": \"reason\"}. JSON only.")
    text = llm.complete(system, f"Columns: {json.dumps(schema)}\nQuestion: {question}")
    # A badly formed reply is an AI failure (fall back to rules), not the user's mistake.
    try:
        spec = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError as exc:
        raise RuntimeError("Unreadable AI reply") from exc
    if "error" in spec:
        raise ValueError(spec["error"])
    check_filters(spec.get("filters") or {}, df, dates, categories)
    return spec


def check_filters(filters, df, dates, categories):
    """Reject filters that would be silently ignored or would match nothing."""
    for col, values in (filters.get("values") or {}).items():
        known = set(df[col].dropna().astype(str)) if col in categories else set()
        if not values or not set(map(str, values)) <= known:
            raise RuntimeError("The AI chose a filter that is not in the data")
    date_filter = filters.get("date")
    if date_filter and date_filter.get("column") not in dates:
        raise RuntimeError("The AI chose an unknown date column")


def answer(question, df):
    note = None
    spec = None
    if llm.available():
        try:
            spec = llm_spec(question, df)
        except ValueError:
            raise
        except Exception:
            note = "The AI service did not respond, so simple matching was used."
    spec = spec or rule_spec(question, df)
    data = apply_filters(df, spec.get("filters"))
    if data.empty:
        raise ValueError("No rows match that question.")
    table = aggregate(data, spec["x"], spec.get("y"), spec.get("agg", "sum"), spec.get("color"),
                      spec.get("grain", "month"), spec.get("top"))
    label = f"{AGGS.get(spec.get('agg'), 'Count of')} {spec.get('y') or 'rows'}" if spec.get("y") else "Row count"
    best = table.loc[table["value"].idxmax()]
    where = best["x"].strftime("%d %b %Y") if hasattr(best["x"], "strftime") else str(best["x"])
    if "color" in table:
        where += f" / {best['color']}"
    text = f"{label} by {spec['x']}: the highest is {where} at {fmt(best['value'])}."
    used = [f"{k} = {', '.join(v)}" for k, v in ((spec.get("filters") or {}).get("values") or {}).items()]
    if used:
        text += f" Filtered to {'; '.join(used)}."
    return {"answer": text, "spec": spec, "table": table, "note": note}
