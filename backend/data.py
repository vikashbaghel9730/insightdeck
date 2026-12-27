"""Loading, cleaning, storing and filtering data."""
import io
import json
import os
import re
import secrets
import sqlite3
import warnings
from contextlib import closing
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, MetaData, Table, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import NullPool

# Read DATABASE_URL and MYSQL_URL from the project's .env file.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

DB_PATH = os.getenv("APP_DB", "insightdeck.db")
MAX_ROWS = 200_000

DRIVERS = {"postgresql": "postgresql+psycopg2", "mysql": "mysql+pymysql"}
ENV_URLS = {"postgresql": "DATABASE_URL", "mysql": "MYSQL_URL"}


def _db():
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS datasets(id TEXT PRIMARY KEY, name TEXT, data BLOB)")
    if "owner" not in [row[1] for row in con.execute("PRAGMA table_info(datasets)")]:
        try:
            con.execute("ALTER TABLE datasets ADD COLUMN owner TEXT")
        except sqlite3.OperationalError as exc:  # another request added it a moment ago
            if "duplicate column" not in str(exc):
                raise
    con.execute("CREATE TABLE IF NOT EXISTS shares(token TEXT PRIMARY KEY, dataset_id TEXT, config TEXT)")
    return con


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Tidy column names, turn number-like and date-like text into real types."""
    df = df.dropna(how="all").dropna(axis=1, how="all").head(MAX_ROWS).copy()
    names = []
    for c in df.columns:
        name, i = str(c).strip() or "column", 2
        base = name
        while name in names:
            name, i = f"{base}_{i}", i + 1
        names.append(name)
    df.columns = names
    for col in df.columns:
        s = df[col]
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        text = s.dropna().astype(str).str.strip()
        if text.empty:
            continue
        stripped = text.str.replace(r"^(₹|\$|€|£|Rs\.?)\s*|[,%]", "", regex=True)
        nums = pd.to_numeric(stripped, errors="coerce")
        if nums.notna().mean() >= 0.95 and not text.str.match(r"^0\d").any():
            df[col] = pd.to_numeric(
                s.astype(str).str.strip().str.replace(r"^(₹|\$|€|£|Rs\.?)\s*|[,%]", "", regex=True),
                errors="coerce")
            continue
        if text.head(200).str.match(r"^\d{1,4}[-/ ]\w{1,9}[-/ ]\d{1,4}").mean() >= 0.8:
            iso = text.str.match(r"^\d{4}").mean() > 0.5
            # Day first (Indian style) unless the data shows the month comes first.
            second = pd.to_numeric(text.str.extract(r"^\d{1,2}[-/](\d{1,2})[-/]")[0], errors="coerce")
            dayfirst = not iso and not (second > 12).any()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                dates = pd.to_datetime(s, errors="coerce", format="mixed", dayfirst=dayfirst)
            if dates.notna().sum() >= 0.8 * len(text):
                df[col] = dates.dt.tz_localize(None) if dates.dt.tz is not None else dates
                continue
        df[col] = s.map(lambda v: None if pd.isna(v) else str(v))
    return df.reset_index(drop=True)


def read_file(name: str, content: bytes) -> pd.DataFrame:
    lower = name.lower()
    if lower.endswith((".xlsx", ".xls")):
        return clean(pd.read_excel(io.BytesIO(content)))
    if lower.endswith(".csv"):
        try:
            return clean(pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="utf-8-sig"))
        except UnicodeDecodeError:
            return clean(pd.read_csv(io.BytesIO(content), sep=None, engine="python", encoding="latin-1"))
    raise ValueError("Upload a .csv, .xlsx or .xls file.")


def engine_for(kind, host, port, database, user, password):
    if kind not in DRIVERS:
        raise ValueError("Database type must be postgresql or mysql.")
    return create_engine(URL.create(DRIVERS[kind], username=user, password=password,
                                    host=host, port=port, database=database))


def configured_databases() -> dict:
    """Which databases have an address in .env. Never returns the address itself."""
    return {kind: bool(os.getenv(name, "").strip()) for kind, name in ENV_URLS.items()}


def env_engine(kind):
    """Connect using DATABASE_URL (PostgreSQL) or MYSQL_URL (MySQL)."""
    if kind not in ENV_URLS:
        raise ValueError("Database type must be postgresql or mysql.")
    name = ENV_URLS[kind]
    text = os.getenv(name, "").strip()
    if not text:
        raise ValueError(f"Add {name} to .env and restart the app.")
    # Messages here must not repeat the address, because it contains the password.
    try:
        url = make_url(text)
    except (ArgumentError, ValueError):
        raise ValueError(f"{name} is not a valid database address. See .env.example.") from None
    # Hosting services often write postgres:// or leave the driver out.
    if url.drivername.split("+")[0] not in {"postgresql": ("postgresql", "postgres"), "mysql": ("mysql",)}[kind]:
        raise ValueError(f"{name} must start with {kind}://")
    # NullPool closes each connection after use instead of leaving it open on the server.
    return create_engine(url.set(drivername=DRIVERS[kind]), poolclass=NullPool,
                         connect_args={"connect_timeout": 10})


def list_tables(engine):
    insp = inspect(engine)
    return insp.get_table_names() + insp.get_view_names()


def read_table(engine, table: str) -> pd.DataFrame:
    if table not in list_tables(engine):
        raise ValueError("That table does not exist.")
    t = Table(table, MetaData(), autoload_with=engine)
    with engine.connect() as con:
        return clean(pd.read_sql(select(t).limit(MAX_ROWS), con))


def save_dataset(name: str, df: pd.DataFrame, owner: str | None = None) -> str:
    if df.empty:
        raise ValueError("No rows found in this data.")
    dataset_id = secrets.token_urlsafe(9)
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    with closing(_db()) as con, con:
        con.execute("INSERT INTO datasets(id, name, data, owner) VALUES(?,?,?,?)",
                    (dataset_id, name, buf.getvalue(), owner))
    return dataset_id


def load_dataset(dataset_id: str):
    with closing(_db()) as con:
        row = con.execute("SELECT name, data FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if not row:
        raise KeyError("Dataset not found. Upload it again.")
    return row[0], pd.read_parquet(io.BytesIO(row[1]))


def latest_dataset_id(owner: str | None = None) -> str:
    """The dataset this user loaded most recently."""
    with closing(_db()) as con:
        row = con.execute("SELECT id FROM datasets WHERE owner IS ? ORDER BY rowid DESC LIMIT 1", (owner,)).fetchone()
    if not row:
        raise KeyError("No data loaded yet. Upload a file or load a table first.")
    return row[0]


def save_share(dataset_id: str, config: dict) -> str:
    load_dataset(dataset_id)
    token = secrets.token_urlsafe(16)
    with closing(_db()) as con, con:
        con.execute("INSERT INTO shares VALUES(?,?,?)", (token, dataset_id, json.dumps(config)))
    return token


def load_share(token: str):
    with closing(_db()) as con:
        row = con.execute("SELECT dataset_id, config FROM shares WHERE token=?", (token,)).fetchone()
    if not row:
        raise KeyError("This share link is not valid.")
    return row[0], json.loads(row[1])


def column_types(df: pd.DataFrame):
    """Split columns into dates, measures (to add up) and categories (to group by)."""
    dates, measures, categories = [], [], []
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):
            dates.append(c)
        elif pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            if re.search(r"(^|[_ ])(id|code|pin|zip|phone|no)$|ID$|Id$|^(year|month)$", c, re.I):
                if s.nunique() <= 50:
                    categories.append(c)
            else:
                measures.append(c)
        elif 1 < s.nunique() <= max(50, len(df) // 10):
            categories.append(c)
    return dates, measures, categories


def apply_filters(df: pd.DataFrame, filters: dict) -> pd.DataFrame:
    filters = filters or {}
    d = filters.get("date") or {}
    if d.get("column") in df.columns:
        if d.get("start"):
            df = df[df[d["column"]] >= pd.Timestamp(d["start"])]
        if d.get("end"):
            df = df[df[d["column"]] < pd.Timestamp(d["end"]) + pd.Timedelta(days=1)]
    for col, values in (filters.get("values") or {}).items():
        if col in df.columns and values:
            df = df[df[col].astype(str).isin([str(v) for v in values])]
    return df
