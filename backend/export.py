"""PDF reports and CSV. Charts are drawn with matplotlib so no browser is needed."""
import io
import os
from datetime import date
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import analytics
from .analysis import aggregate, default_charts, fmt, insights, kpis, top_insights

BLUE, INK, MUTED = colors.HexColor("#2F6FE4"), colors.HexColor("#1B2433"), colors.HexColor("#5F6B7C")
PALE, EDGE = colors.HexColor("#F1F5FD"), colors.HexColor("#D5E0F5")

# This font comes with matplotlib and has symbols, such as the rupee sign, that Helvetica lacks.
FONTS = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
pdfmetrics.registerFont(TTFont("Report", os.path.join(FONTS, "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("Report-Bold", os.path.join(FONTS, "DejaVuSans-Bold.ttf")))


def build_csv(df) -> bytes:
    """Filtered rows as CSV. Text that a spreadsheet could run as a formula is quoted."""
    safe = df.copy()
    for col in safe.select_dtypes(include=["object", "string"]).columns:
        safe[col] = safe[col].map(
            lambda v: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v)
    # utf-8-sig lets Excel show symbols such as the rupee sign correctly.
    return safe.to_csv(index=False).encode("utf-8-sig")


def chart_png(df, spec):
    t = aggregate(df, spec["x"], spec.get("y"), spec.get("agg", "sum"), spec.get("color"),
                  spec.get("grain", "month"), spec.get("top"))
    fig = Figure(figsize=(7, 3.4), dpi=150)
    ax = fig.subplots()
    kind = spec.get("type", "bar")
    if kind == "heatmap" and "color" in t:
        p = t.pivot(index="color", columns="x", values="value")
        fig.colorbar(ax.imshow(p.values, aspect="auto", cmap="Blues"), ax=ax)
        ax.set_xticks(range(len(p.columns)), [str(v)[:10] for v in p.columns], rotation=30)
        ax.set_yticks(range(len(p.index)), p.index)
    elif kind == "pie" and "color" not in t and (t["value"] >= 0).all():
        s = t.head(10)
        ax.pie(s["value"], labels=s["x"].astype(str), autopct="%1.0f%%")
    else:
        p = t.pivot(index="x", columns="color", values="value") if "color" in t else t.set_index("x")[["value"]]
        if hasattr(p.index, "strftime"):
            p.index = p.index.strftime("%d %b %y")
        elif "color" not in t:
            p = p.head(20)
        p.plot(ax=ax, kind=kind if kind in ("line", "area") else "bar",
               legend="color" in t, **({"stacked": False} if kind == "area" else {}),
               **({} if "color" in t else {"color": "#2F6FE4"}))
        ax.yaxis.set_major_formatter(lambda v, _: fmt(v))
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_xlabel("")
        ax.tick_params(axis="x", rotation=30)
    ax.set_title(f"{spec.get('y') or 'Rows'} by {spec['x']}")
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    buf.seek(0)
    return buf


def build_pdf(name, df, charts):
    out = io.BytesIO()
    st = getSampleStyleSheet()
    story = [Paragraph(f"InsightDeck report: {escape(name)}", st["Title"])]
    if len(df):
        cards = kpis(df)
        table = Table([[c["label"] for c in cards], [c["value"] for c in cards]],
                      colWidths=[520 / len(cards)] * len(cards))
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                   ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
                                   ("FONTSIZE", (0, 0), (-1, 0), 8),
                                   ("ALIGN", (0, 0), (-1, -1), "CENTER")]))
        story += [table, Spacer(1, 14)]
    story.append(Paragraph("Insights", st["Heading2"]))
    story += [Paragraph(escape(n), st["Normal"], bulletText="•") for n in insights(df)]
    if len(df):
        for spec in charts:
            story += [Spacer(1, 14), Image(chart_png(df, spec), width=500, height=243)]
    SimpleDocTemplate(out, pagesize=A4, leftMargin=36, rightMargin=36).build(story)
    return out.getvalue()


def shorten(text, limit):
    text = str(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def describe_filters(filters):
    """The active filters in words, so a filtered report cannot be mistaken for the full picture."""
    parts = [f"{col}: {', '.join(map(str, values))}"
             for col, values in ((filters or {}).get("values") or {}).items() if values]
    d = (filters or {}).get("date") or {}
    if d.get("start") or d.get("end"):
        parts.append(f"{d.get('column')}: {d.get('start') or 'start'} to {d.get('end') or 'end'}")
    return shorten("Filters: " + "; ".join(parts), 300) if parts else "All data, no filters"


def report_kpis(df, columns=None):
    """Every KPI on the Dashboard: the top row, then the KPI Cards tab without repeats."""
    top = [{**c, "note": ""} for c in kpis(df)]
    cards = analytics.kpi_cards(df, analytics.find_columns(df, columns))["cards"]
    shown = {c["label"] for c in top}
    return top + [c for c in cards if c["note"] not in shown]


def first_chart(df, charts):
    """The first chart that can be drawn, or None."""
    for spec in [*charts, *default_charts(df)]:
        try:
            return chart_png(df, spec)
        except (ValueError, KeyError, TypeError):
            continue
    return None


def build_report(name, df, charts, filters=None, columns=None):
    """One styled page: all KPIs, the top 3 insights and one chart."""
    def style(size, color=INK, bold=False, **extra):
        return ParagraphStyle("report", fontName="Report-Bold" if bold else "Report", fontSize=size,
                              leading=size * 1.35, textColor=color, **extra)

    def text(value, st, limit=300):
        return Paragraph(escape(shorten(value, limit)), st)

    width = A4[0] - 72
    header = Table([[text("InsightDeck Report", style(18, colors.white, True))],
                    [text(name, style(10, colors.white), 120)]], colWidths=[width])
    header.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), BLUE), ("LEFTPADDING", (0, 0), (-1, -1), 14),
                                ("TOPPADDING", (0, 0), (-1, 0), 12), ("BOTTOMPADDING", (0, -1), (-1, -1), 12)]))
    about = f"{date.today():%d %b %Y}  |  {len(df):,} rows  |  {describe_filters(filters)}"
    story = [header, Spacer(1, 8), text(about, style(8, MUTED), 400)]

    heading = style(12, BLUE, True, spaceBefore=14, spaceAfter=6)
    story.append(Paragraph("Key numbers", heading))
    cells = [[text(c["label"], style(7.5, MUTED), 60), text(c["value"], style(13, INK, True), 40),
              text(c["note"], style(6.5, MUTED), 80)] for c in report_kpis(df, columns)]
    rows = [cells[i:i + 4] for i in range(0, len(cells), 4)]
    rows[-1] += [""] * (4 - len(rows[-1]))
    grid = Table(rows, colWidths=[width / 4] * 4)
    grid.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PALE), ("GRID", (0, 0), (-1, -1), 0.75, EDGE),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 9),
                              ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story.append(grid)

    story.append(Paragraph("Top insights", heading))
    body = style(9.5, spaceAfter=5, leftIndent=16)
    story += [Paragraph(escape(shorten(note, 300)), body, bulletText=f"{i}.")
              for i, note in enumerate(top_insights(df), 1)]

    chart = first_chart(df, charts)
    if chart:
        story += [Paragraph("Chart", heading), Image(chart, width=width, height=width * 3.4 / 7)]

    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36,
                      title=f"InsightDeck Report: {name}", author="InsightDeck").build(story)
    return out.getvalue()
