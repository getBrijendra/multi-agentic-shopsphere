"""Multi-agent system (LangGraph).

    context  ->  supervisor  <->  {catalog | erp | crm | digital | lake | action} agents  ->  answer

- context:    retrieves relevant datasets/terms from Qdrant (indexed DataHub context graph) and
              annotates each with the user's OPA access decision (no LLM call).
- supervisor: LLM router; decides which specialist to call next and with what task.
- specialists: ReAct agents (langchain create_agent), each owning one source's governed tools.
- action:     posts to Slack / exports to Google Sheets as the user (Arcade), after an OPA "share" check.
- answer:     writes the final answer, citing datasets and stating any masking / denials.
"""
from __future__ import annotations

import operator
import time
from typing import Annotated, Literal, TypedDict

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from . import config
from .auth import User
from .catalog import SOURCE_LABELS, get_catalog
from .governance import audit, authorize
from .tools import action_tools, catalog_tools, mongo_tool, sql_tool
from .tracing import trace_context
from .vectorstore import search

MAX_HOPS = 6
SPECIALISTS = {
    "catalog_agent": ("catalog", "Metadata questions: what data exists, definitions, owners, domains, tags/PII, lineage."),
    "erp_agent": ("erp", "Queries ERP (SQLite): products, categories, suppliers, warehouses, inventory, orders, order_items."),
    "crm_agent": ("crm", "Queries CRM (Postgres): customers, addresses, loyalty, support tickets, campaigns."),
    "digital_agent": ("digital", "Queries MongoDB: product reviews, clickstream sessions, carts."),
    "lake_agent": ("lake", "Queries the S3 data lake (DuckDB): payments, shipments, daily_sales."),
    "action_agent": ("action", "Acts as the user in external apps: posts a message to Slack, or exports the latest "
                               "query result to a new Google Sheet."),
}
DIALECT_NOTES = {
    "erp": "SQLite. Dates are TEXT 'YYYY-MM-DD HH:MM:SS' -> use strftime('%Y-%m', order_date) etc. "
           "orders.customer_id refers to CRM customers (different database: you cannot join them here).",
    "crm": "PostgreSQL. Always use schema-qualified names (crm.customers ...). Timestamps are timestamptz.",
    "lake": "DuckDB over S3. Views: payments (CSV), shipments (JSON lines; tracking is a list of structs), "
            "daily_sales (Parquet). Hive partition columns year, month exist on all three.",
    "digital": "MongoDB aggregation pipelines. Nested fields use dot paths (product.sku, device.type). "
               "clickstream_sessions.events is an array: use $unwind to analyse events.",
}


class Route(BaseModel):
    next: Literal["catalog_agent", "erp_agent", "crm_agent", "digital_agent", "lake_agent", "action_agent", "FINISH"]
    task: str = Field(description="Precise, self-contained instruction for that agent (include any IDs/values "
                                  "from earlier findings it needs). Empty when FINISH.")
    reason: str = Field(description="One short sentence explaining the routing decision.")


class State(TypedDict, total=False):
    question: str
    history: list[dict]
    context: str
    context_keys: list[str]
    route: dict
    hops: int
    findings: Annotated[list[dict], operator.add]
    steps: Annotated[list[dict], operator.add]
    answer: str


def _llm():
    kwargs = {"model": config.OPENAI_MODEL}
    if not config.OPENAI_MODEL.startswith(("gpt-5", "o1", "o3", "o4")):
        kwargs["temperature"] = 0
    return ChatOpenAI(**kwargs)


def _history_text(history: list[dict]) -> str:
    turns = history[-6:]
    return "\n".join(f"{t['role']}: {t['content'][:600]}" for t in turns) or "(none)"


def build_graph(user: User, trace: list):
    """Graph is built per request so tools are bound to the authenticated user."""
    llm = _llm()
    cat = get_catalog()
    results: list = []        # governed query results of this request (what action_agent may share)

    # ---------------------------------------------------------------- context agent (retrieval)
    def context_node(state: State) -> dict:
        t0 = time.time()
        query = state["question"]
        if state.get("history"):
            query = state["history"][-1]["content"][:300] + "\n" + query
        hits = search(query, k=7)
        lines, keys, access = [], [], {}
        for h in hits:
            if h.metadata.get("kind") == "dataset":
                ds = cat.get(h.metadata["key"])
                d = authorize(user, "query", ds)
                keys.append(ds.key)
                access[ds.key] = {"allow": d.allow, "masked": d.masked_columns, "reason": d.reason}
                flag = (f"ACCESS: allowed{'; masked for this user: ' + ', '.join(d.masked_columns) if d.masked_columns else ''}"
                        if d.allow else f"ACCESS: DENIED ({d.reason})")
                lines.append(ds.to_text() + "\n" + flag)
            else:
                lines.append(h.page_content)
        step = {"type": "context", "agent": "context_agent", "datasets": keys, "access": access,
                "ms": int((time.time() - t0) * 1000)}
        return {"context": "\n\n".join(lines), "context_keys": keys, "hops": 0, "steps": [step]}

    # ---------------------------------------------------------------- supervisor
    router = llm.with_structured_output(Route)

    def supervisor_node(state: State) -> dict:
        if state.get("hops", 0) >= MAX_HOPS:
            r = Route(next="FINISH", task="", reason="Hop limit reached.")
        else:
            findings = "\n\n".join(f"[{f['agent']}] task: {f['task']}\nresult: {f['result'][:2500]}"
                                   for f in state.get("findings", [])) or "(none yet)"
            agents = "\n".join(f"- {k}: {v[1]}" for k, v in SPECIALISTS.items())
            r = router.invoke([
                SystemMessage(content=(
                    "You are the supervisor of a team of data agents at ShopSphere Retail. Data lives in 4 sources "
                    "(ERP SQLite, CRM Postgres, Digital MongoDB, S3 data lake). Pick the next agent, or FINISH when "
                    "the findings are enough to answer.\n"
                    f"Agents:\n{agents}\n\nRules:\n"
                    "- Each agent can only query its own source; for cross-source questions call agents one after "
                    "another and pass the concrete keys (customer_id, order_number, sku) found earlier in the task.\n"
                    "- Respect ACCESS flags in the context: do not send agents to datasets marked DENIED; FINISH and "
                    "let the answer explain the restriction instead.\n"
                    "- Pure metadata questions (where is X, what does Y mean, who owns Z, lineage, PII) -> catalog_agent.\n"
                    "- action_agent ONLY when the user explicitly asks to post to Slack or export to a Google Sheet, and "
                    "only after the data agents have produced the findings to share. For a sheet export, the LAST data "
                    "query must be the one to export. Give it the exact message/channel or sheet title. If it reports "
                    "a needs_authorization link or a policy denial, FINISH (do not retry).\n"
                    "- Do not call the same agent with the same task twice. Prefer FINISH once the question is answered."
                )),
                HumanMessage(content=(
                    f"User: {user.username} roles={user.roles}\n\nConversation so far:\n{_history_text(state.get('history', []))}"
                    f"\n\nQuestion: {state['question']}\n\nRelevant context from the DataHub context graph:\n"
                    f"{state['context']}\n\nFindings so far:\n{findings}"
                )),
            ])
        step = {"type": "route", "agent": "supervisor", "next": r.next, "task": r.task, "reason": r.reason}
        return {"route": r.model_dump(), "hops": state.get("hops", 0) + 1, "steps": [step]}

    # ---------------------------------------------------------------- specialists
    def schema_brief(source: str) -> str:
        return "\n\n".join(ds.to_text() for ds in cat.datasets.values() if ds.source == source)

    def make_specialist(name: str):
        source = SPECIALISTS[name][0]
        tools = catalog_tools(user, trace, name)
        if source in ("erp", "crm", "lake"):
            tools = [sql_tool(user, trace, name, source, results)] + tools[1:2]         # + get_dataset
            prompt_schemas = schema_brief(source)
        elif source == "digital":
            tools = [mongo_tool(user, trace, name, results)] + tools[1:2]
            prompt_schemas = schema_brief(source)
        elif source == "action":
            tools = action_tools(user, trace, name, results)
            prompt_schemas = ("(none: you share results the data agents already retrieved; "
                              "OPA decides whether they may leave ShopSphere)")
        else:
            prompt_schemas = "Use the tools to look up metadata."
        system = (
            f"You are the {name} at ShopSphere Retail. {SPECIALISTS[name][1]}\n"
            f"User: {user.username}, roles {user.roles}. Data access is enforced by policy (OPA): if a tool "
            "returns 'Access denied' or masked columns, do NOT try to work around it; report it plainly.\n"
            + (f"Dialect notes: {DIALECT_NOTES[source]}\n" if source in DIALECT_NOTES else "")
            + "Write efficient aggregate queries (never dump whole tables). If a query errors, fix it and retry "
              "(max 3 attempts). Finish with a concise factual summary of what you found, including the key "
              "numbers/IDs, the datasets used, and any masking or denials.\n\n"
            f"Datasets available to you (from DataHub):\n{prompt_schemas}"
        )
        agent = create_agent(llm, tools, system_prompt=system, name=name)

        def node(state: State) -> dict:
            task = state["route"]["task"] or state["question"]
            t0 = time.time()
            out = agent.invoke({"messages": [HumanMessage(content=task)]}, {"recursion_limit": 16})
            result = out["messages"][-1].content
            return {"findings": [{"agent": name, "task": task, "result": result}],
                    "steps": [{"type": "finding", "agent": name, "task": task, "result": result,
                               "ms": int((time.time() - t0) * 1000)}]}
        return node

    # ---------------------------------------------------------------- answer
    def answer_node(state: State) -> dict:
        findings = "\n\n".join(f"[{f['agent']}] {f['result']}" for f in state.get("findings", [])) or "(no data agents called)"
        governance = [t for t in trace if t.get("type") == "tool" and (t.get("masked") or not t.get("ok"))]
        gov = "\n".join(f"- {t['tool']}: " + ("masked " + str(t["masked"]) if t.get("masked") else
                                               "needs authorization: " + t["needs_authorization"]
                                               if t.get("needs_authorization") else str(t.get("error")))
                        for t in governance) or "(none)"
        msg = llm.invoke([
            SystemMessage(content=(
                "You are ShopSphere's data assistant. Answer the user's question using ONLY the findings and the "
                "DataHub context below. Be concise; use a small markdown table when showing figures. "
                "End with a 'Sources' line listing the datasets used (e.g. crm.customers, erp.orders). "
                "If any data was masked or access was denied by policy, say so clearly and neutrally (which "
                "dataset/columns and why), and never guess masked values. "
                "If a Slack post or Google Sheet export happened, say so (with the sheet link). If it needs "
                "authorization, tell the user to connect the app via the given link and then ask again."
            )),
            HumanMessage(content=(
                f"User: {user.username} roles={user.roles}\nConversation so far:\n"
                f"{_history_text(state.get('history', []))}\n\nQuestion: {state['question']}\n\n"
                f"Findings from agents:\n{findings}\n\nGovernance events:\n{gov}\n\n"
                f"DataHub context:\n{state['context'][:6000]}"
            )),
        ])
        return {"answer": msg.content, "steps": [{"type": "answer", "agent": "answer_agent"}]}

    g = StateGraph(State)
    g.add_node("context_agent", context_node)
    g.add_node("supervisor", supervisor_node)
    for name in SPECIALISTS:
        g.add_node(name, make_specialist(name))
        g.add_edge(name, "supervisor")
    g.add_node("answer_agent", answer_node)
    g.add_edge(START, "context_agent")
    g.add_edge("context_agent", "supervisor")
    g.add_conditional_edges("supervisor", lambda s: "answer_agent" if s["route"]["next"] == "FINISH" else s["route"]["next"],
                            [*SPECIALISTS, "answer_agent"])
    g.add_edge("answer_agent", END)
    return g.compile()


def ask(user: User, question: str, history: list[dict] | None = None) -> dict:
    trace: list[dict] = []
    t0 = time.time()
    graph = build_graph(user, trace)
    with trace_context(user):
        state = graph.invoke({"question": question, "history": history or []},
                             {"recursion_limit": 40, "run_name": "shopsphere_chat"})
    # merge tool-level trace entries after the step of the agent that produced them
    steps = []
    for s in state["steps"]:
        if s["type"] == "finding":
            steps += [t for t in trace if t["agent"] == s["agent"] and not t.get("_used")]
            for t in trace:
                if t["agent"] == s["agent"]:
                    t["_used"] = True
        steps.append(s)
    for t in steps:
        t.pop("_used", None)
    datasets = sorted({d for t in trace for d in t.get("datasets", [])})
    audit(user, "question", {"question": question, "datasets": datasets,
                             "agents": [s["agent"] for s in state["steps"] if s["type"] == "finding"],
                             "seconds": round(time.time() - t0, 1)})
    authorizations = sorted({t["needs_authorization"] for t in trace if t.get("needs_authorization")})
    return {"answer": state["answer"], "steps": steps, "datasets": datasets, "authorizations": authorizations,
            "seconds": round(time.time() - t0, 1), "sources": SOURCE_LABELS}
