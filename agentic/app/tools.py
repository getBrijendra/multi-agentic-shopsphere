"""LangChain tools, created per request and bound to the authenticated user.

Every data tool goes through governed_sql / governed_mongo (OPA + masking + audit), and every call
is appended to `trace` so the UI can show which datasets were touched and what the policy decided.
Successful results are also kept in `results` so the action tools (Slack / Google Sheets via Arcade)
can share them; sharing is checked by OPA (action="share") first.
"""
from __future__ import annotations

import json

from langchain_core.tools import tool

from . import actions, config
from .auth import User
from .catalog import get_catalog
from .data_access import QueryResult, governed_mongo, governed_sql
from .governance import authorize
from .vectorstore import search


def _record(trace: list, agent: str, tool_name: str, args: dict, r: QueryResult, results: list | None = None):
    if results is not None and r.ok:
        results.append(r)
    trace.append({
        "type": "tool", "agent": agent, "tool": tool_name, "args": args, "ok": r.ok,
        "datasets": r.datasets, "rows": len(r.rows), "masked": r.masked, "error": r.error,
        "decisions": [{"dataset": d.dataset, "allow": d.allow, "reason": d.reason,
                       "masked_columns": d.masked_columns} for d in r.decisions],
    })


def catalog_tools(user: User, trace: list, agent: str):
    cat = get_catalog()

    @tool
    def search_catalog(query: str) -> str:
        """Semantic search over the DataHub context graph (datasets, columns, glossary terms).
        Returns the best matching datasets / terms with a short summary."""
        hits = search(query, k=5)
        trace.append({"type": "tool", "agent": agent, "tool": "search_catalog", "args": {"query": query},
                      "ok": True, "datasets": [h.metadata["key"] for h in hits]})
        return "\n\n".join(h.page_content[:900] for h in hits)

    @tool
    def get_dataset(name: str) -> str:
        """Full metadata for one dataset (e.g. 'crm.customers', 'erp.orders', 'lake.payments',
        'digital.carts'): description, domain, owners, tags, glossary, lineage, all columns,
        plus whether the CURRENT USER may query it and which columns are masked for them."""
        ds = cat.get(name)
        if not ds:
            return f"Unknown dataset '{name}'. Known: {sorted(cat.datasets)}"
        d = authorize(user, "query", ds)
        trace.append({"type": "tool", "agent": agent, "tool": "get_dataset", "args": {"name": name},
                      "ok": True, "datasets": [ds.key]})
        access = ("You CAN query it." + (f" Masked for you: {d.masked_columns}." if d.masked_columns else "")
                  if d.allow else f"You CANNOT query it: {d.reason}")
        return ds.to_text() + f"\nAccess for {user.username}: {access}"

    @tool
    def get_lineage(name: str, direction: str = "both", depth: int = 3) -> str:
        """Lineage of a dataset from DataHub. direction: 'upstream', 'downstream' or 'both'."""
        ds = cat.get(name)
        if not ds:
            return f"Unknown dataset '{name}'."

        def walk(key, attr, level, seen):
            out = []
            node = cat.get(key)
            if not node or level > depth:
                return out
            for nxt in getattr(node, attr):
                if nxt not in seen:
                    seen.add(nxt)
                    out.append(("  " * level) + f"- {nxt}")
                    out += walk(nxt, attr, level + 1, seen)
            return out

        parts = []
        if direction in ("upstream", "both"):
            parts += [f"Upstream of {ds.key}:"] + (walk(ds.key, "upstream", 1, set()) or ["  (none)"])
        if direction in ("downstream", "both"):
            parts += [f"Downstream of {ds.key}:"] + (walk(ds.key, "downstream", 1, set()) or ["  (none)"])
        trace.append({"type": "tool", "agent": agent, "tool": "get_lineage", "args": {"name": name},
                      "ok": True, "datasets": [ds.key]})
        return "\n".join(parts)

    @tool
    def glossary(term: str = "") -> str:
        """Business glossary definitions from DataHub. Empty term lists all terms."""
        items = cat.glossary.items()
        if term:
            items = [(k, v) for k, v in items if term.lower() in k.lower()] or items
        return "\n".join(f"- {k}: {v}" for k, v in items)

    return [search_catalog, get_dataset, get_lineage, glossary]


def sql_tool(user: User, trace: list, agent: str, source: str, results: list | None = None):
    names = {"erp": "run_erp_sql", "crm": "run_crm_sql", "lake": "run_lake_sql"}
    docs = {
        "erp": "Run ONE read-only SQLite SELECT on the ERP database (tables: categories, suppliers, warehouses, "
               "products, inventory, orders, order_items).",
        "crm": "Run ONE read-only PostgreSQL SELECT on the CRM database. Always schema-qualify tables: "
               "crm.customers, crm.addresses, crm.loyalty_accounts, crm.support_tickets, crm.marketing_campaigns, "
               "crm.campaign_responses.",
        "lake": "Run ONE read-only DuckDB SELECT over the S3 data lake views: payments, shipments, daily_sales.",
    }

    def run(sql: str) -> str:
        r = governed_sql(user, source, sql)
        _record(trace, agent, names[source], {"sql": sql}, r, results)
        return r.for_llm()

    run.__name__ = names[source]
    run.__doc__ = docs[source] + (" Results are limited to 200 rows; restricted columns come back masked; "
                                  "access may be denied by policy. Returns JSON.")
    return tool(run)


def mongo_tool(user: User, trace: list, agent: str, results: list | None = None):
    @tool
    def run_mongo_aggregate(collection: str, pipeline_json: str) -> str:
        """Run a read-only MongoDB aggregation pipeline on ONE collection of the 'digital' database
        (product_reviews, clickstream_sessions, carts). pipeline_json is a JSON array of stages,
        e.g. '[{"$match": {"rating": {"$lte": 2}}}, {"$group": {"_id": "$product.sku", "n": {"$sum": 1}}}]'.
        $lookup/$out/$merge are not allowed. Results limited to 200 docs. Returns JSON."""
        try:
            pipeline = json.loads(pipeline_json)
            assert isinstance(pipeline, list)
        except (json.JSONDecodeError, AssertionError):
            return json.dumps({"ok": False, "error": "pipeline_json must be a JSON array of stages"})
        r = governed_mongo(user, collection, pipeline)
        _record(trace, agent, "run_mongo_aggregate", {"collection": collection, "pipeline": pipeline}, r, results)
        return r.for_llm()

    return run_mongo_aggregate


def action_tools(user: User, trace: list, agent: str, results: list):
    """External actions run as the user through Arcade. OPA decides first whether the data may leave."""
    cat = get_catalog()

    def share_check(target: str, rs: list[QueryResult]) -> list[str]:
        """OPA action="share" for every dataset behind the results; returns the deny reasons."""
        denied = []
        for r in rs:
            output = [{"name": c, "tags": ["PII"] if c in r.pii_output else []} for c in r.columns]
            for key in r.datasets:
                d = authorize(user, "share", cat.get(key), {"target": target, "output": output})
                if not d.allow:
                    denied.append(d.reason)
        return denied

    def finish(tool_name: str, args: dict, datasets: list[str], out: dict) -> str:
        trace.append({"type": "tool", "agent": agent, "tool": tool_name, "args": args, "ok": out.get("ok", False),
                      "datasets": datasets, "error": out.get("error", ""),
                      "needs_authorization": out.get("needs_authorization")})
        return json.dumps(out, default=str)

    @tool
    def post_to_slack(message: str, channel: str = "") -> str:
        """Post a message to a Slack channel AS THE CURRENT USER (via Arcade). Use only when the user explicitly
        asks to post/share to Slack. The message must summarise data already retrieved by the data agents in this
        request. channel: name without '#' (default channel if empty). If the result contains
        'needs_authorization', the user must open that link to connect Slack and then ask again."""
        channel = (channel or config.SLACK_DEFAULT_CHANNEL).lstrip("#")
        rs = [r for r in results if r.ok]
        if not rs:      # nothing governed to check: never post free text that OPA has not seen the source of
            return json.dumps({"ok": False, "error": "No query result in this request to share; ask a data agent first."})
        datasets = sorted({k for r in rs for k in r.datasets})
        denied = share_check("slack", rs)
        if denied:
            return finish("post_to_slack", {"channel": channel}, datasets,
                          {"ok": False, "error": "Sharing denied by policy: " + " | ".join(denied)})
        out = actions.run(user, config.ARCADE_SLACK_TOOL, {"channel_name": channel, "message": message})
        return finish("post_to_slack", {"channel": channel}, datasets, out)

    @tool
    def export_to_sheet(title: str) -> str:
        """Export the most recent query result of this request to a NEW Google Sheet owned by the current user
        (via Arcade). Use only when the user explicitly asks for a sheet/export. The rows come from the governed
        result itself (already masked); you do not pass any data. If the result contains 'needs_authorization',
        the user must open that link to connect Google and then ask again."""
        rs = [r for r in results if r.ok and r.rows]
        if not rs:
            return json.dumps({"ok": False, "error": "No query result in this request to export; ask a data agent first."})
        r = rs[-1]
        denied = share_check("google_sheets", [r])
        if denied:
            return finish("export_to_sheet", {"title": title}, r.datasets,
                          {"ok": False, "error": "Sharing denied by policy: " + " | ".join(denied)})
        out = actions.run(user, config.ARCADE_SHEETS_TOOL, {"title": title, "requests": [_sheet_cells(r)]})
        if out.get("ok"):
            out = {"ok": True, "rows_exported": len(r.rows), "masked_columns": r.masked,
                   "sheet": _sheet_link(out.get("value"))}
        return finish("export_to_sheet", {"title": title}, r.datasets, out)

    return [post_to_slack, export_to_sheet]


def _cell(v) -> dict:
    if isinstance(v, bool):
        return {"userEnteredValue": {"boolValue": v}}
    if isinstance(v, (int, float)):
        return {"userEnteredValue": {"numberValue": v}}
    if v is None:
        return {}
    return {"userEnteredValue": {"stringValue": v if isinstance(v, str) else json.dumps(v, default=str)}}


def _sheet_cells(r: QueryResult) -> dict:
    """Sheets API updateCells request: header row + result rows (values already masked)."""
    cols = r.columns
    rows = [{"values": [_cell(c) for c in cols]}] + [{"values": [_cell(row.get(c)) for c in cols]} for row in r.rows]
    return {"updateCells": {"range": {"sheetId": 0, "startRowIndex": 0, "startColumnIndex": 0,
                                      "endRowIndex": len(rows), "endColumnIndex": len(cols)},
                            "rows": rows, "fields": "userEnteredValue"}}


def _sheet_link(value) -> str:
    """Arcade's response shape varies by toolkit version: find the URL or id of the new sheet."""
    if isinstance(value, dict):
        for k in ("spreadsheet_url", "spreadsheetUrl", "url"):
            if value.get(k):
                return value[k]
        sid = value.get("spreadsheet_id") or value.get("spreadsheetId") or value.get("id")
        if sid:
            return f"https://docs.google.com/spreadsheets/d/{sid}"
        for v in value.values():
            if isinstance(v, dict) and (link := _sheet_link(v)):
                return link
        return ""
    return str(value or "")
