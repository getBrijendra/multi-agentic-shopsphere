"""LangSmith tracing, kept deliberately small (and off without LANGSMITH_API_KEY).

What reaches LangSmith: the run tree (agents, routes, tools), latency, token usage, the question,
supervisor tasks, tool arguments (SQL / pipelines), row counts and policy outcomes.
What never does: data rows, LLM prompt/response text, retrieved context, findings or answers -
they are replaced by "<hidden: N chars>" so no customer data (or PII) leaves ShopSphere.
"""
from __future__ import annotations

import json
from contextlib import nullcontext
from functools import lru_cache

from . import config
from .auth import User

HIDE = {"rows", "messages", "content", "context", "findings", "history", "answer", "result", "text",
        "generations", "steps", "message", "page_content"}
MAX_STR = 300


def _hidden(v) -> str:
    return f"<hidden: {len(v) if isinstance(v, (str, list, dict)) else 1} {'chars' if isinstance(v, str) else 'items'}>"


def _scrub(v, depth: int = 0):
    if depth > 6:
        return "<…>"
    if isinstance(v, dict):
        return {k: (_hidden(x) if k in HIDE else _scrub(x, depth + 1)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_scrub(x, depth + 1) for x in v[:20]] + ([f"<+{len(v) - 20} more>"] if len(v) > 20 else [])
    if isinstance(v, str):
        if v[:1] in "[{":                      # tool outputs are JSON strings: drop rows, keep the summary
            try:
                return json.dumps(_scrub(json.loads(v), depth + 1), default=str)[:MAX_STR * 3]
            except ValueError:
                pass
        return v if len(v) <= MAX_STR else v[:MAX_STR] + "…"
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if hasattr(v, "content"):                  # LangChain message objects
        return {"type": type(v).__name__, "content": _hidden(str(v.content))}
    return str(v)[:100]


@lru_cache(maxsize=1)
def _client():
    from langsmith import Client
    return Client(api_key=config.LANGSMITH_API_KEY, hide_inputs=_scrub, hide_outputs=_scrub,
                  omit_traced_runtime_info=True)


def trace_context(user: User):
    """Wrap one chat request; every LangGraph/LangChain run inside it goes to LangSmith, scrubbed."""
    if not config.LANGSMITH_API_KEY:
        return nullcontext()
    from langsmith import tracing_context
    return tracing_context(enabled=True, client=_client(), project_name=config.LANGSMITH_PROJECT,
                           tags=["shopsphere"], metadata={"user": user.username, "roles": user.roles})
