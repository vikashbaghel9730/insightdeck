"""Claude API calls with a double-check on every number.

How ask() works (summarize() follows steps 2 to 5 for the dashboard summary):
  1. Claude turns the question into a chart description (which columns, which calculation).
  2. Pandas does all the maths. These results are the "facts".
  3. Claude writes the answer using placeholders such as {F1.value}, never typing numbers itself.
  4. This file checks the placeholders, then fills in the real numbers.
  5. analysis.verify_answer() works every number out again from the raw rows and compares.
If two drafts fail (a "mismatch"), a plain answer written by the code is shown instead.
"""
import json
import os
import re
from contextvars import ContextVar
from pathlib import Path

import httpx
import pandas as pd
from dotenv import load_dotenv

from .analysis import (FREQ, aggregate, default_agg, insights, period_name, ranked_measures, show_number,
                       verify_answer, verify_text)
from .data import column_types

# Read ANTHROPIC_API_KEY from the project's .env file.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

API_URL = "https://api.anthropic.com/v1/messages"
MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")

# Key sent by the Settings page. It applies to one request only.
request_key: ContextVar[str] = ContextVar("request_key", default="")
# False when the user's plan does not include AI. Also set for one request only.
allowed: ContextVar[bool] = ContextVar("allowed", default=True)

PLACEHOLDER = re.compile(r"\{([A-Z_0-9]+)\.(name|value|share)\}")


def api_key() -> str:
    """The key from Settings wins over the one in .env."""
    return request_key.get() or os.getenv("ANTHROPIC_API_KEY", "")


def available() -> bool:
    return allowed.get() and bool(api_key())


def complete(system: str, user: str) -> str:
    """One call to Claude. Returns only the reply text."""
    r = httpx.post(
        API_URL,
        headers={"x-api-key": api_key(), "anthropic-version": "2023-06-01"},
        json={
            "model": MODEL,
            # The model's thinking also counts towards this limit, so leave room.
            "max_tokens": 4000,
            "output_config": {"effort": "low"},
            "system": system,
            "messages": [{"role": "user", "content": user}],
        },
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    if body.get("stop_reason") in ("refusal", "max_tokens"):
        raise RuntimeError(f"The AI reply was not complete ({body['stop_reason']}).")
    # Replies can start with "thinking" blocks, so pick blocks by type.
    text = "".join(b.get("text", "") for b in body["content"] if b.get("type") == "text")
    if not text.strip():
        raise RuntimeError("The AI reply was empty.")
    return text


def build_facts(data, spec, table):
    """Every number the AI is allowed to use, keyed by a short reference."""
    y, agg, grain = spec.get("y"), spec.get("agg", "sum"), spec.get("grain")
    grain = grain if grain in FREQ else "month"
    additive = agg in ("sum", "count") or not y
    total = None
    if additive:
        total = float(data[y].sum() if y and agg == "sum" else data[y].count() if y else len(data))

    def name_of(row):
        label = period_name(row["x"], grain)
        return f"{label} / {row['color']}" if "color" in table else label

    # Highest ten groups, plus the lowest one.
    ranked = table.sort_values("value", ascending=False)
    picked = ranked.head(10)
    if len(ranked) > 10:
        picked = pd.concat([picked, ranked.tail(1)])
    # For dates, the newest two periods matter even if they are not in the top ten.
    is_time = spec["x"] in data and pd.api.types.is_datetime64_any_dtype(data[spec["x"]])
    if is_time and "color" not in table:
        picked = pd.concat([picked, table.tail(2)]).drop_duplicates(subset=["x"])

    can_share = additive and total and total > 0 and (table["value"] >= 0).all()
    facts = {}
    # to_dict keeps whole-number group names whole (2024, not 2024.0).
    for i, row in enumerate(picked.to_dict("records"), 1):
        facts[f"F{i}"] = {"name": name_of(row), "value": float(row["value"])}
        if can_share:
            facts[f"F{i}"]["share"] = float(row["value"]) / total * 100

    if total is not None:
        facts["TOTAL"] = {"name": "total of all matching rows", "value": total}
    facts["MATCHING_ROWS"] = {"name": "number of matching rows", "value": len(data)}

    # Change between the last two periods (skipped if the last month is unfinished).
    if is_time and "color" not in table and len(table) >= 2:
        unfinished = grain == "month" and data[spec["x"]].max().day < 25
        prev, last = table.iloc[-2], table.iloc[-1]
        if not unfinished and prev["value"]:
            facts["CHANGE"] = {
                "name": f"percent change from {name_of(prev)} to {name_of(last)}",
                "value": float((last["value"] - prev["value"]) / abs(prev["value"]) * 100),
            }
    return facts


def sentences(text):
    """Split into sentences. Each bullet line counts as its own sentence."""
    return re.split(r"(?<=[.!?])\s+|\n+", text)


def check(template, facts, group_names, allowed_text):
    """Return a list of problems. An empty list means the draft passed."""
    problems = []
    refs = PLACEHOLDER.findall(template)

    for ref, field in refs:
        if ref not in facts or field not in facts[ref]:
            problems.append(f"{{{ref}.{field}}} does not exist.")
    if not any(field != "name" for _, field in refs):
        problems.append("The answer does not use any calculated number.")

    # Whatever is left after removing placeholders and known words must have no digits.
    rest = PLACEHOLDER.sub(" ", template)
    for text in sorted(allowed_text, key=len, reverse=True):
        rest = re.sub(re.escape(text), " ", rest, flags=re.I)
    if re.search(r"\d", rest):
        problems.append("A number was typed by hand instead of using a placeholder.")
    for name in group_names:
        if len(name) > 1 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", rest, re.I):
            problems.append(f"'{name}' was typed by hand. Use its .name placeholder.")

    # A row's number must sit in the same sentence as that row's own name.
    for sentence in sentences(template):
        found = PLACEHOLDER.findall(sentence)
        named = {ref for ref, field in found if field == "name"}
        for ref, field in found:
            if re.match(r"([A-Z]_)?F\d", ref) and field != "name" and ref not in named:
                problems.append(f"{{{ref}.{field}}} needs {{{ref}.name}} in the same sentence.")
    return problems


def write_checked(system, prompt, facts, group_names, allowed, verify, extra_check=None):
    """Ask Claude for a text and double-check it, with one retry.

    verify(text, used_refs) recalculates the numbers in the finished text.
    Returns (text, result). text is None when the code-written answer must be used.
    """
    problems = []
    try:
        for _ in range(2):  # one try, then one retry that explains what was wrong
            extra = f"\nYour last answer was rejected: {' '.join(problems)}" if problems else ""
            template = complete(system, prompt + extra).strip()
            problems = check(template, facts, group_names, allowed)
            if extra_check:
                problems += extra_check(template)
            if not problems:
                text = PLACEHOLDER.sub(
                    lambda m: facts[m[1]]["name"] if m[2] == "name"
                    # Summary references have a prefix (A_CHANGE); drop it to pick the number style.
                    else show_number(re.sub(r"^[A-Z]_", "", m[1]), m[2], facts[m[1]][m[2]]), template)
                used = list(dict.fromkeys((r, f) for r, f in PLACEHOLDER.findall(template) if f != "name"))
                result = verify(text, used)
                if result["verified"]:
                    return text, result
                problems = result["problems"]
        return None, {"status": "mismatch", "problems": problems}
    except (httpx.HTTPError, json.JSONDecodeError, RuntimeError, KeyError) as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return None, {"status": "fallback",
                      "note": f"The AI service did not answer{f' (error {code})' if code else ''}, "
                              "so this answer was written by the code."}


def ask(question: str, dataframe: pd.DataFrame):
    """Answer a question. Returns (answer_text, verification_dict)."""
    from . import nlq
    from .data import apply_filters

    # Steps 1 and 2: choose the calculation and let Pandas work it out.
    result = nlq.answer(question, dataframe)
    spec, table = result["spec"], result["table"]
    data = apply_filters(dataframe, spec.get("filters"))
    facts = build_facts(data, spec, table)

    verification = {
        # no_ai, verified, mismatch (AI drafts failed the check) or fallback (AI unavailable)
        "status": "no_ai",
        "verified": False,  # True only when an AI-written answer passed the check
        "calculation": spec,
        "rows_used": len(data),
        "numbers": [],
        "problems": [],
        "note": result["note"],
        "chart": {"spec": spec, "table": table},
    }

    def claims_for(used_refs):
        """The raw, unrounded numbers behind an answer."""
        return [{"ref": ref, "label": facts[ref]["name"], "field": field, "raw_value": facts[ref][field]}
                for ref, field in used_refs]

    def finish(text, used_refs):
        verification["numbers"] = claims_for(used_refs)
        return text, verification

    # The code-written answer quotes the highest group (F1).
    code_refs = [("F1", "value")]
    if not available():
        return finish(result["answer"], code_refs)

    # Words that may legitimately contain digits: column names, filter values and years.
    filters = spec.get("filters") or {}
    allowed = [str(c) for c in dataframe.columns]
    allowed += [str(v) for values in (filters.get("values") or {}).values() for v in values]
    date_filter = filters.get("date") or {}
    allowed += [str(date_filter[k])[:4] for k in ("start", "end") if date_filter.get(k)]

    group_names = {str(v) for v in table["x"] if not isinstance(v, pd.Timestamp)}
    if "color" in table:
        group_names |= set(table["color"].astype(str))
    group_names -= set(allowed)

    system = (
        "You are a business analyst. Answer the question in one to three short sentences.\n"
        "Use ONLY the facts given. Never type a digit or a group name yourself: write placeholders "
        "such as {F1.name}, {F1.value}, {F1.share}, {TOTAL.value}, {CHANGE.value}. "
        "When you give a row's value or share, put that row's .name in the same sentence. "
        "Value and share placeholders already include K, M or %. "
        "Do not calculate anything new and do not guess causes."
    )
    prompt = json.dumps({"question": question, "calculation": spec, "facts": facts}, default=str)

    text, result_check = write_checked(
        system, prompt, facts, group_names, allowed,
        lambda text, used: verify_answer(text, data, spec, claims_for(used), allowed))
    verification.update(result_check)
    if text is not None:
        return text, verification
    return finish(result["answer"], code_refs)


def summary_sources(df):
    """The calculations a summary may use: each main measure over time and by category."""
    dates, measures, categories = column_types(df)
    sources = []

    def add(data, spec, table, keep):
        """Keep only the facts worth mentioning."""
        facts = {ref: fact for ref, fact in build_facts(data, spec, table).items() if keep(ref, fact)}
        sources.append({"data": data, "spec": spec, "facts": facts, "measure": spec["y"] or "rows",
                        "groups": {str(v) for v in table["x"] if not isinstance(v, pd.Timestamp)}})

    for m in ranked_measures(measures)[:3] or [None]:
        agg = default_agg(m) if m else "count"
        data = df.dropna(subset=[m]) if m else df
        if data.empty:
            continue
        if dates and data[dates[0]].notna().any():
            d, timed = dates[0], data
            months = data[d].dt.to_period("M")
            # Leave out a last month that is clearly unfinished, as insights() does.
            if months.nunique() > 2 and data[d].max().day < 25:
                timed = data[months < months.max()]
            spec = {"x": d, "y": m, "agg": agg, "grain": "month"}
            table = aggregate(timed, d, m, agg)
            rows = [table["value"].idxmax(), table["value"].idxmin(), *table.index[-2:]]
            names = {period_name(table.loc[r, "x"], "month") for r in rows}
            add(timed, spec, table, lambda ref, fact: ref == "CHANGE" or fact["name"] in names)
            for fact in sources[-1]["facts"].values():
                fact.pop("share", None)  # a single month's share of all time says little
        # The total, plus the top three groups when there is a category.
        x = categories[0] if categories else df.columns[0]
        spec = {"x": x, "y": m, "agg": agg}
        top = ("F1", "F2", "F3") if categories else ()
        add(data, spec, aggregate(data, x, m, agg), lambda ref, fact: ref == "TOTAL" or ref in top)
        if not categories:
            sources[-1]["groups"] = set()
    return [s for s in sources if s["facts"]]


def summarize(df):
    """Summary with three actions. Returns (text, verification_dict), checked like ask()."""
    sources = dict(zip("ABCDEFGH", summary_sources(df)))
    verification = {"status": "no_ai", "verified": False, "calculation": [s["spec"] for s in sources.values()],
                    "rows_used": len(df), "numbers": [], "problems": [], "note": None}
    plain = "\n".join(f"- {line}" for line in insights(df))
    if not available() or not sources:
        return plain, verification

    # Give every fact a unique reference, such as A_F1 or B_TOTAL.
    facts = {f"{p}_{ref}": {**fact, "measure": s["measure"]}
             for p, s in sources.items() for ref, fact in s["facts"].items()}
    allowed = [str(c) for c in df.columns]
    group_names = set().union(*(s["groups"] for s in sources.values())) - set(allowed)

    def plain_words(text):
        return re.sub(r"[_\-]+", " ", text.lower())

    def names_measure(template):
        """A number must sit in the same sentence as the measure it belongs to."""
        return [f"{{{ref}.{field}}} needs the word '{facts[ref]['measure']}' in the same sentence."
                for sentence in sentences(template) for ref, field in PLACEHOLDER.findall(sentence)
                if field != "name" and ref in facts
                and plain_words(facts[ref]["measure"]) not in plain_words(PLACEHOLDER.sub(" ", sentence))]

    def verify(text, used):
        claims = {p: [] for p in sources}
        for full, field in used:
            prefix, ref = full.split("_", 1)
            fact = facts[full]
            claims[prefix].append({"ref": ref, "measure": fact["measure"], "label": fact["name"],
                                   "field": field, "raw_value": fact[field]})
        return verify_text(text, [(s["data"], s["spec"], claims[p]) for p, s in sources.items()], allowed)

    system = (
        "You are a business analyst. Write a summary of two to four short sentences, then three suggested "
        "actions as lines starting with '- '.\n"
        "Use ONLY the facts given. Never type a digit, a month or a group name yourself: write placeholders "
        "such as {A_F1.name}, {A_F1.value}, {B_F1.share}, {B_TOTAL.value}, {A_CHANGE.value}. "
        "When you give a row's value or share, put that row's .name in the same sentence. "
        "Whenever you give a number, write its measure's name, exactly as given, in the same sentence. "
        "Value and share placeholders already include K, M, % or a minus sign. "
        "Do not number the actions. Do not calculate anything new and do not guess causes."
    )
    prompt = json.dumps({"calculations": {p: s["spec"] for p, s in sources.items()}, "facts": facts}, default=str)
    text, result = write_checked(system, prompt, facts, group_names, allowed, verify, names_measure)
    verification.update(result)
    return (plain if text is None else text), verification
