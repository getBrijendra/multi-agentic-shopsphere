"""Reads the DataHub context graph and normalises it into DatasetContext records.

Each record knows both the governance metadata (domain, tags, PII columns, owners, glossary)
and where the data physically lives (which source + table/collection/view to query).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from . import config
from .datahub_queries import GET_DATASET, GLOSSARY_TERMS, SEARCH_DATASETS

# DataHub platform -> agent source name
SOURCES = {
    "sqlite": "erp",        # SQLite ERP
    "postgres": "crm",      # Postgres CRM
    "mongodb": "digital",   # MongoDB
    "s3": "lake",           # S3 data lake (queried via DuckDB views)
}
SOURCE_LABELS = {
    "erp": "ERP (SQLite)", "crm": "CRM (Postgres)", "digital": "Digital (MongoDB)", "lake": "Data lake (S3)",
}


@dataclass
class Column:
    name: str
    type: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)


@dataclass
class DatasetContext:
    urn: str
    key: str                  # e.g. crm.customers, erp.orders, digital.carts, lake.payments
    source: str               # erp | crm | digital | lake
    physical: str             # how to query it: table / schema.table / collection / DuckDB view
    platform: str
    description: str
    domain: str               # domain id, e.g. "customer"
    domain_name: str
    owners: list[str]
    tags: list[str]
    terms: list[str]
    columns: list[Column]
    upstream: list[str]
    downstream: list[str]

    @property
    def tagged_columns(self) -> dict[str, list[str]]:
        return {c.name: c.tags for c in self.columns if c.tags}

    def to_text(self) -> str:
        """Text used for embedding and for LLM context."""
        cols = []
        for c in self.columns:
            extra = []
            if c.tags:
                extra.append("tags=" + ",".join(c.tags))
            if c.terms:
                extra.append("terms=" + ",".join(c.terms))
            cols.append(f"  - {c.name} ({c.type}){': ' + c.description if c.description else ''}"
                        f"{' [' + '; '.join(extra) + ']' if extra else ''}")
        return "\n".join([
            f"Dataset {self.key}  [{SOURCE_LABELS[self.source]}; query as `{self.physical}`]",
            f"Domain: {self.domain_name}. Owners: {', '.join(self.owners) or 'n/a'}.",
            f"Tags: {', '.join(self.tags) or 'none'}. Glossary: {', '.join(self.terms) or 'none'}.",
            f"Description: {self.description}",
            f"Upstream: {', '.join(self.upstream) or 'none'}. Downstream: {', '.join(self.downstream) or 'none'}.",
            "Columns:", *cols,
        ])


def _gql(query: str, variables: dict | None = None) -> dict:
    headers = {"Content-Type": "application/json"}
    if config.DATAHUB_TOKEN:
        headers["Authorization"] = f"Bearer {config.DATAHUB_TOKEN}"
    r = httpx.post(f"{config.DATAHUB_GMS_URL}/api/graphql", json={"query": query, "variables": variables or {}},
                   headers=headers, timeout=30)
    r.raise_for_status()
    body = r.json()
    if body.get("errors"):
        raise RuntimeError(f"DataHub GraphQL error: {body['errors'][:2]}")
    return body["data"]


def _key_and_physical(platform: str, name: str) -> tuple[str, str, str]:
    """Map a DataHub dataset name to (source, key, physical name used in queries)."""
    source = SOURCES[platform]
    leaf = name.split("/")[-1].split(".")[-1]
    if source == "crm":
        return source, f"crm.{leaf}", f"crm.{leaf}"          # Postgres schema.table
    return source, f"{source}.{leaf}", leaf                   # SQLite table / Mongo collection / DuckDB view


def _names(tag_block) -> list[str]:
    return [t["tag"]["properties"]["name"] if t["tag"].get("properties") else t["tag"]["name"]
            for t in ((tag_block or {}).get("tags") or [])]


def _terms(term_block) -> list[str]:
    return [t["term"]["properties"]["name"] if t["term"].get("properties") else t["term"]["name"]
            for t in ((term_block or {}).get("terms") or [])]


def _to_context(e: dict, urn_to_key: dict[str, str]) -> DatasetContext | None:
    platform = e["platform"]["name"]
    if platform not in SOURCES:
        return None
    source, key, physical = _key_and_physical(platform, e["name"] if platform != "s3" else e["urn"].split(",")[1])
    editable = {f["fieldPath"]: f for f in ((e.get("editableSchemaMetadata") or {}).get("editableSchemaFieldInfo") or [])}
    columns = []
    for f in ((e.get("schemaMetadata") or {}).get("fields") or []):
        ed = editable.get(f["fieldPath"], {})
        columns.append(Column(name=f["fieldPath"], type=f.get("nativeDataType") or "",
                              description=ed.get("description") or f.get("description") or "",
                              tags=_names(ed.get("tags")), terms=_terms(ed.get("glossaryTerms"))))
    dom = (e.get("domain") or {}).get("domain") or {}
    owners = []
    for o in ((e.get("ownership") or {}).get("owners") or []):
        ow = o["owner"]
        owners.append(((ow.get("properties") or {}).get("displayName") or ow.get("name")) if ow["__typename"] == "CorpGroup"
                      else ow.get("username"))
    rel = lambda block: [urn_to_key.get(r["entity"]["urn"], r["entity"]["urn"])
                         for r in ((block or {}).get("relationships") or [])]
    return DatasetContext(
        urn=e["urn"], key=key, source=source, physical=physical, platform=platform,
        description=((e.get("editableProperties") or {}).get("description")
                     or (e.get("properties") or {}).get("description") or ""),
        domain=dom.get("urn", "urn:li:domain:unknown").split(":")[-1],
        domain_name=(dom.get("properties") or {}).get("name", "Unassigned"),
        owners=[o for o in owners if o], tags=_names(e.get("tags")), terms=_terms(e.get("glossaryTerms")),
        columns=columns, upstream=rel(e.get("upstream")), downstream=rel(e.get("downstream")),
    )


class Catalog:
    """In-memory snapshot of the context graph (refreshable)."""

    def __init__(self):
        self.datasets: dict[str, DatasetContext] = {}
        self.glossary: dict[str, str] = {}

    def refresh(self) -> "Catalog":
        entities, start = [], 0
        while True:
            page = _gql(SEARCH_DATASETS, {"start": start, "count": 100})["search"]
            entities += [r["entity"] for r in page["searchResults"] if r["entity"]]
            start += 100
            if start >= page["total"]:
                break
        urn_to_key = {}
        for e in entities:
            if e["platform"]["name"] in SOURCES:
                name = e["name"] if e["platform"]["name"] != "s3" else e["urn"].split(",")[1]
                urn_to_key[e["urn"]] = _key_and_physical(e["platform"]["name"], name)[1]
        self.datasets = {}
        for e in entities:
            ctx = _to_context(e, urn_to_key)
            if ctx:
                self.datasets[ctx.key] = ctx
        self.glossary = {}
        for r in _gql(GLOSSARY_TERMS)["search"]["searchResults"]:
            t = r["entity"]
            if t and t.get("properties"):
                self.glossary[t["properties"]["name"]] = t["properties"].get("definition") or ""
        return self

    def get(self, key_or_name: str) -> DatasetContext | None:
        k = key_or_name.strip().strip("`\"").lower()
        if k in self.datasets:
            return self.datasets[k]
        for ds in self.datasets.values():   # accept bare names like "customers" or "payments"
            if k in (ds.physical.lower(), ds.key.split(".", 1)[1]):
                return ds
        return None

    def by_source(self, source: str) -> dict[str, DatasetContext]:
        """physical name (lower-case, unqualified) -> dataset, for one source."""
        return {ds.physical.split(".")[-1].lower(): ds for ds in self.datasets.values() if ds.source == source}


_catalog: Catalog | None = None


def get_catalog(refresh: bool = False) -> Catalog:
    global _catalog
    if _catalog is None or refresh:
        _catalog = Catalog().refresh()
    return _catalog
