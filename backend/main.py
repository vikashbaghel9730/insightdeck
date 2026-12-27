"""FastAPI service. Interactive docs at http://127.0.0.1:8000/docs"""
import json
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.exc import SQLAlchemyError

load_dotenv()

from . import accounts, analysis, analytics, data, export, finance, llm, payment  # noqa: E402

app = FastAPI(title="InsightDeck API")
app.include_router(accounts.router)
app.include_router(payment.router)
app.include_router(payment.webhook_router)
app.add_exception_handler(accounts.Unavailable, payment.service_down)

# These work without signing in. The webhook checks Razorpay's signature instead.
OPEN = {"/health", "/api/health", "/api/webhook", "/docs", "/openapi.json"}
SAMPLES = Path(__file__).resolve().parents[1] / "sample_data"


def who(token):
    person = accounts.identify(token)
    return person, accounts.access(person)


@app.middleware("http")
async def read_caller(request: Request, call_next):
    """Pick up the Claude key and the signed-in user that the frontend sends with each request."""
    person, plan = None, {"ai": True}
    if accounts.configured() and request.url.path not in OPEN:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        try:
            person, plan = await run_in_threadpool(who, token if scheme.lower() == "bearer" else "")
        except accounts.NotSignedIn:
            return JSONResponse({"detail": "Please sign in again."}, status_code=401)
        except accounts.Unavailable as exc:
            return payment.service_down(request, exc)
    # Each request runs in its own context, so these values never reach another user's request.
    llm.request_key.set(request.headers.get("x-api-key", ""))
    llm.allowed.set(plan["ai"])
    accounts.current.set(person)
    return await call_next(request)


@app.exception_handler(ValueError)
def bad_request(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(KeyError)
def not_found(_: Request, exc: KeyError):
    return JSONResponse({"detail": str(exc.args[0])}, status_code=404)


def records(df):
    return json.loads(df.to_json(orient="records", date_format="iso"))


def describe(dataset_id):
    name, df = data.load_dataset(dataset_id)
    dates, measures, categories = data.column_types(df)
    return {
        "id": dataset_id, "name": name, "rows": len(df), "columns": list(df.columns),
        "dates": dates, "measures": measures, "categories": categories,
        "values": {c: sorted(df[c].dropna().astype(str).unique().tolist()) for c in categories},
        "date_range": {d: [str(df[d].min().date()), str(df[d].max().date())]
                       for d in dates if df[d].notna().any()},
        "default_charts": analysis.default_charts(df),
        "preview": records(df.head(20)), "ai": llm.available(),
    }


class DbConn(BaseModel):
    kind: str
    host: str
    port: int
    database: str
    user: str
    password: SecretStr = SecretStr("")
    table: str | None = None

    def engine(self):
        return data.engine_for(self.kind, self.host, self.port, self.database, self.user,
                               self.password.get_secret_value())


def owner():
    person = accounts.current.get()
    return person and person["id"]


def store(name, df, count=True):
    """Save loaded data. On the free plan it uses up one upload."""
    if df.empty:
        raise ValueError("No rows found in this data.")
    if count:
        accounts.count_load()
    return describe(data.save_dataset(name, df, owner()))


def is_sample(content):
    return any(content == p.read_bytes() for p in SAMPLES.glob("*.csv"))


class TableChoice(BaseModel):
    table: str


class View(BaseModel):
    filters: dict = Field(default_factory=dict)
    charts: list[dict] = Field(default_factory=list)


class AnalyticsView(View):
    columns: dict[str, str] = Field(default_factory=dict)  # role -> column, for wrong guesses


class FinanceView(AnalyticsView):
    inputs: finance.Inputs = Field(default_factory=finance.Inputs)


class Question(View):
    question: str


class ApiQuestion(Question):
    dataset_id: str | None = None  # left out: the dataset loaded most recently


def filtered(dataset_id, view: View):
    name, df = data.load_dataset(dataset_id)
    return name, data.apply_filters(df, view.filters)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/upload")
def upload(file: UploadFile = File(...)):
    accounts.check_can_load()
    content = file.file.read(50 * 1024 * 1024 + 1)
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(413, "File is larger than 50 MB.")
    try:
        df = data.read_file(file.filename, content)
    except ValueError:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Could not read this file: {exc}")
    return store(file.filename, df, count=not is_sample(content))  # sample data is free


@app.post("/db/tables")
def tables(conn: DbConn):
    try:
        return {"tables": data.list_tables(conn.engine())}
    except SQLAlchemyError:
        raise HTTPException(400, "Could not connect. Check host, port, database, user and password.")


@app.post("/db/load")
def load_table(conn: DbConn):
    accounts.check_can_load()
    try:
        df = data.read_table(conn.engine(), conn.table or "")
    except SQLAlchemyError:
        raise HTTPException(400, "Could not read that table.")
    return store(conn.table, df)


def shared_engine(kind):
    if not accounts.shared_databases_allowed():
        raise HTTPException(403, "The databases in .env are not shared with users. Enter your own details instead.")
    return data.env_engine(kind)


@app.get("/db/{kind}/tables")
def env_tables(kind: Literal["postgresql", "mysql"]):
    """Tables in the database set by DATABASE_URL or MYSQL_URL in .env."""
    engine = shared_engine(kind)
    try:
        return {"tables": data.list_tables(engine)}
    except (SQLAlchemyError, TypeError):  # TypeError: an option in the URL that the driver does not know
        raise HTTPException(400, f"Could not connect. Check {data.ENV_URLS[kind]} in .env.")


@app.post("/db/{kind}/load")
def load_env_table(kind: Literal["postgresql", "mysql"], choice: TableChoice):
    accounts.check_can_load()
    engine = shared_engine(kind)
    try:
        df = data.read_table(engine, choice.table)
    except (SQLAlchemyError, TypeError):
        raise HTTPException(400, "Could not read that table.")
    return store(choice.table, df)


@app.get("/datasets/{dataset_id}")
def dataset(dataset_id: str):
    return describe(dataset_id)


@app.post("/datasets/{dataset_id}/dashboard")
def dashboard(dataset_id: str, view: View):
    _, df = filtered(dataset_id, view)
    charts = []
    for spec in view.charts:
        try:
            t = analysis.aggregate(df, spec["x"], spec.get("y"), spec.get("agg", "sum"), spec.get("color"),
                                   spec.get("grain", "month"), spec.get("top"))
            charts.append({"spec": spec, "data": records(t)})
        except (ValueError, KeyError, TypeError) as exc:
            charts.append({"spec": spec, "data": [], "error": str(exc)})
    return {"kpis": analysis.kpis(df), "insights": analysis.insights(df), "charts": charts, "rows": len(df)}


@app.post("/datasets/{dataset_id}/analytics")
def analytics_tools(dataset_id: str, view: AnalyticsView):
    _, df = filtered(dataset_id, view)
    return analytics.run_all(df, view.columns)


@app.post("/datasets/{dataset_id}/finance")
def finance_tools(dataset_id: str, view: FinanceView):
    _, df = filtered(dataset_id, view)
    return finance.run_all(df, view.columns, view.inputs)


@app.post("/datasets/{dataset_id}/summary")
def summary(dataset_id: str, view: View):
    if not llm.allowed.get():
        raise HTTPException(402, "The AI summary is part of the Pro and Team plans. Upgrade in Settings.")
    if not llm.available():
        raise HTTPException(400, "Add ANTHROPIC_API_KEY to .env to use the AI summary.")
    _, df = filtered(dataset_id, view)
    if df.empty:
        raise HTTPException(400, "No rows match the current filters.")
    text, verification = llm.summarize(df)
    return {"summary": text, "note": verification["note"], "verification": verification}


@app.post("/datasets/{dataset_id}/ask")
def ask(dataset_id: str, q: Question):
    _, df = filtered(dataset_id, q)
    try:
        answer, verification = llm.ask(q.question, df)
    except (TypeError, AttributeError):
        raise HTTPException(400, "I could not turn that into a chart. Try rewording it.")
    chart = verification.pop("chart")
    return {"answer": answer, "spec": chart["spec"], "table": records(chart["table"]),
            "note": verification["note"], "verification": verification}


@app.post("/datasets/{dataset_id}/pdf")
def pdf(dataset_id: str, view: View):
    name, df = filtered(dataset_id, view)
    return Response(export.build_pdf(name, df, view.charts), media_type="application/pdf")


@app.post("/datasets/{dataset_id}/report")
def report(dataset_id: str, view: AnalyticsView):
    """One styled page: all KPIs, the top 3 insights and one chart."""
    name, df = filtered(dataset_id, view)
    if df.empty:
        raise HTTPException(400, "No rows match the current filters.")
    pdf_bytes = export.build_report(name, df, view.charts, view.filters, view.columns)
    return Response(pdf_bytes, media_type="application/pdf")


@app.post("/datasets/{dataset_id}/csv")
def csv_export(dataset_id: str, view: View):
    name, df = filtered(dataset_id, view)
    return Response(export.build_csv(df), media_type="text/csv")


@app.post("/datasets/{dataset_id}/share")
def share(dataset_id: str, view: View):
    return {"token": data.save_share(dataset_id, view.model_dump())}


@app.get("/share/{token}")
def shared(token: str):
    dataset_id, config = data.load_share(token)
    return {"dataset": describe(dataset_id), "config": config}


# Simple API for other programs. Without a dataset_id, the dataset loaded most recently is used.

@app.get("/api/health")
def api_health():
    """Says which databases are set in .env. It does not connect to them."""
    return {"ok": True, "ai": llm.available(), "databases": {
        kind: ready and accounts.shared_databases_allowed()
        for kind, ready in data.configured_databases().items()}}


@app.get("/api/kpis")
def api_kpis(dataset_id: str | None = None):
    dataset_id = dataset_id or data.latest_dataset_id(owner())
    name, df = data.load_dataset(dataset_id)
    return {"dataset_id": dataset_id, "name": name, "rows": len(df), "kpis": analysis.kpis(df)}


@app.get("/api/insights")
def api_insights(dataset_id: str | None = None):
    dataset_id = dataset_id or data.latest_dataset_id(owner())
    name, df = data.load_dataset(dataset_id)
    return {"dataset_id": dataset_id, "name": name, "rows": len(df), "insights": analysis.insights(df)}


@app.post("/api/ask")
def api_ask(q: ApiQuestion):
    dataset_id = q.dataset_id or data.latest_dataset_id(owner())
    return {"dataset_id": dataset_id, **ask(dataset_id, q)}
