"""Governed access to the four sources. Every call:
  1. resolves the referenced datasets through the DataHub catalog,
  2. asks OPA for a decision per dataset (deny / allow with masked columns),
  3. validates the query (sqlglot) and runs it with read-only credentials,
  4. masks restricted columns in the result and writes an audit record.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache

import duckdb
from bson import ObjectId
from pymongo import MongoClient
from sqlalchemy import create_engine, text

from . import config
from .auth import User
from .catalog import get_catalog
from .governance import Decision, audit, authorize, mask_rows
from .sql_guard import SQLRejected, check_masked_usage, output_columns_to_mask, parse

DIALECT = {"erp": "sqlite", "crm": "postgres", "lake": "duckdb"}


@dataclass
class QueryResult:
    ok: bool
    source: str
    datasets: list[str] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    masked: list[str] = field(default_factory=list)
    pii_output: list[str] = field(default_factory=list)   # result columns derived from PII-tagged columns
    truncated: bool = False
    error: str = ""

    def for_llm(self) -> str:
        if not self.ok:
            return json.dumps({"ok": False, "error": self.error,
                               "policy": [d.reason for d in self.decisions if not d.allow]}, default=str)
        return json.dumps({"ok": True, "datasets": self.datasets, "row_count": len(self.rows),
                           "truncated": self.truncated, "masked_columns": self.masked,
                           "rows": self.rows[:50]}, default=_json_default)


def _json_default(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, ObjectId):
        return str(v)
    return str(v)


# ---------------------------------------------------------------- connections (read-only)
@lru_cache(maxsize=1)
def _pg_engine():
    return create_engine(config.CRM_PG_DSN, pool_pre_ping=True)


@lru_cache(maxsize=1)
def _mongo():
    return MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)[config.MONGO_DB]


def _duck() -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with views over the S3 data lake (moto locally, real S3 in prod)."""
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    endpoint = config.S3_ENDPOINT_URL
    secret = [f"TYPE S3", f"REGION '{config.AWS_REGION}'",
              f"KEY_ID '{_env('AWS_ACCESS_KEY_ID')}'", f"SECRET '{_env('AWS_SECRET_ACCESS_KEY')}'"]
    if endpoint:
        host = endpoint.split("://", 1)[1]
        secret += [f"ENDPOINT '{host}'", "URL_STYLE 'path'", f"USE_SSL {str(endpoint.startswith('https')).lower()}"]
    con.execute(f"CREATE SECRET lake ({', '.join(secret)});")
    b = config.S3_BUCKET
    con.execute(f"CREATE VIEW payments AS SELECT * FROM read_csv_auto('s3://{b}/raw/payments/*/*/*.csv', hive_partitioning=true)")
    con.execute(f"CREATE VIEW shipments AS SELECT * FROM read_json_auto('s3://{b}/raw/shipments/*/*/*.jsonl', format='newline_delimited', hive_partitioning=true)")
    con.execute(f"CREATE VIEW daily_sales AS SELECT * FROM read_parquet('s3://{b}/curated/daily_sales/*/*/*.parquet', hive_partitioning=true)")
    return con


def _env(name):
    import os
    return os.getenv(name, "")


def _run_sql(source: str, sql: str) -> tuple[list[str], list[tuple]]:
    if source == "erp":
        con = sqlite3.connect(f"file:{config.ERP_SQLITE_PATH.as_posix()}?mode=ro", uri=True)
        try:
            cur = con.execute(sql)
            return [d[0] for d in cur.description], cur.fetchmany(config.MAX_ROWS + 1)
        finally:
            con.close()
    if source == "crm":
        with _pg_engine().connect() as conn:
            res = conn.execute(text(sql))
            return list(res.keys()), [tuple(r) for r in res.fetchmany(config.MAX_ROWS + 1)]
    if source == "lake":
        con = _duck()
        try:
            cur = con.execute(sql)
            return [d[0] for d in cur.description], cur.fetchmany(config.MAX_ROWS + 1)
        finally:
            con.close()
    raise ValueError(source)


# ---------------------------------------------------------------- public API
def governed_sql(user: User, source: str, sql: str) -> QueryResult:
    cat = get_catalog()
    tables = cat.by_source(source)
    res = QueryResult(ok=False, source=source)
    try:
        pq = parse(sql, DIALECT[source], set(tables))
    except SQLRejected as e:
        res.error = str(e)
        audit(user, "query_rejected", {"source": source, "sql": sql, "error": res.error})
        return res

    masked: set[str] = set()
    for t in sorted(pq.tables):
        ds = tables[t]
        d = authorize(user, "query", ds)
        res.decisions.append(d)
        res.datasets.append(ds.key)
        masked |= {c.lower() for c in d.masked_columns}
    denied = [d for d in res.decisions if not d.allow]
    if denied:
        res.error = "Access denied by policy: " + " | ".join(d.reason for d in denied)
        return res
    try:
        check_masked_usage(pq, masked)
        cols, rows = _run_sql(source, sql)
    except SQLRejected as e:
        res.error = str(e)
        audit(user, "query_rejected", {"source": source, "sql": sql, "error": res.error})
        return res
    except Exception as e:  # noqa: BLE001 - surface DB errors to the agent so it can fix its SQL
        res.error = f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
        return res

    res.truncated = len(rows) > config.MAX_ROWS
    to_mask = output_columns_to_mask(pq, masked, cols)
    pii = {c.name.lower() for t in pq.tables for c in tables[t].columns if "PII" in c.tags}
    res.pii_output = sorted(output_columns_to_mask(pq, pii, cols))
    res.ok, res.columns, res.masked = True, cols, sorted(to_mask)
    res.rows = mask_rows([dict(zip(cols, r)) for r in rows[:config.MAX_ROWS]], to_mask)
    audit(user, "query", {"source": source, "sql": sql, "datasets": res.datasets,
                          "rows": len(res.rows), "masked": res.masked})
    return res


FORBIDDEN_STAGES = {"$out", "$merge", "$function", "$accumulator", "$where", "$lookup", "$unionWith", "$graphLookup"}


def governed_mongo(user: User, collection: str, pipeline: list[dict]) -> QueryResult:
    """Run an aggregation pipeline on one collection (read-only, no cross-collection stages)."""
    res = QueryResult(ok=False, source="digital")
    ds = get_catalog().by_source("digital").get(collection.lower())
    if not ds:
        res.error = f"Unknown collection '{collection}'. Allowed: {sorted(get_catalog().by_source('digital'))}"
        return res
    stages = json.dumps(pipeline)
    bad = [s for s in FORBIDDEN_STAGES if f'"{s}"' in stages]
    if bad:
        res.error = f"Pipeline stages {bad} are not allowed."
        return res
    d = authorize(user, "query", ds)
    res.decisions, res.datasets = [d], [ds.key]
    if not d.allow:
        res.error = "Access denied by policy: " + d.reason
        return res
    masked = set(d.masked_columns)
    if masked and any(m in stages for m in masked):
        res.error = f"Fields {sorted(masked)} are restricted for your role and cannot be used in the pipeline."
        return res
    try:
        docs = list(_mongo()[ds.physical].aggregate(pipeline + [{"$limit": config.MAX_ROWS + 1}], maxTimeMS=15000))
    except Exception as e:  # noqa: BLE001
        res.error = f"{type(e).__name__}: {str(e)[:300]}"
        return res
    res.truncated = len(docs) > config.MAX_ROWS
    rows = [json.loads(json.dumps(doc, default=_json_default)) for doc in docs[:config.MAX_ROWS]]
    res.ok, res.masked = True, sorted(masked)
    res.rows = mask_rows(rows, masked)
    res.columns = sorted({k for r in res.rows for k in r})
    pii = {c.name for c in ds.columns if "PII" in c.tags}
    res.pii_output = sorted({k for k in res.columns if k in pii} | {f for f in pii if f'"${f}' in stages})
    audit(user, "query", {"source": "digital", "collection": ds.physical, "pipeline": pipeline,
                          "rows": len(res.rows), "masked": res.masked})
    return res
