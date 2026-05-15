"""Arcade.dev: runs third-party tools (Slack, Google Sheets) *as the logged-in user*.

- Arcade holds each user's OAuth token, keyed by user_id = Keycloak username. The first call for a
  provider returns an authorization URL; the user connects once and retries.
- Arcade only answers "may the agent use this user's Slack/Google account". What data may be shared
  is decided by OPA (action="share") in tools.py *before* anything is sent here.
- Every call is written to the local audit log with Arcade's execution id (Arcade keeps its own log too).
"""
from __future__ import annotations

from functools import lru_cache

from . import config
from .auth import User
from .governance import audit


def enabled() -> bool:
    return bool(config.ARCADE_API_KEY)


@lru_cache(maxsize=1)
def _client():
    from arcadepy import Arcade
    return Arcade(api_key=config.ARCADE_API_KEY)


def run(user: User, tool_name: str, inputs: dict) -> dict:
    """Returns {"ok": True, "value": ...} | {"ok": False, "needs_authorization": url} | {"ok": False, "error": ...}."""
    if not enabled():
        return {"ok": False, "error": "External actions are disabled (ARCADE_API_KEY is not set)."}
    from arcadepy import ArcadeError
    try:
        auth = _client().tools.authorize(tool_name=tool_name, user_id=user.username)
        if auth.status != "completed":
            audit(user, "action_needs_auth", {"tool": tool_name})
            return {"ok": False, "tool": tool_name, "needs_authorization": auth.url}
        resp = _client().tools.execute(tool_name=tool_name, input=inputs, user_id=user.username)
    except ArcadeError as e:
        audit(user, "action", {"tool": tool_name, "ok": False, "error": str(e)[:300]})
        return {"ok": False, "tool": tool_name, "error": f"Arcade error: {str(e)[:300]}"}

    out = resp.output
    if out and out.authorization and out.authorization.status != "completed":
        return {"ok": False, "tool": tool_name, "needs_authorization": out.authorization.url}
    error = (out.error.message if out and out.error else None) or (None if resp.success else "Tool execution failed.")
    audit(user, "action", {"tool": tool_name, "ok": error is None, "arcade_execution_id": resp.execution_id,
                           "error": error})
    if error:
        return {"ok": False, "tool": tool_name, "error": error}
    return {"ok": True, "tool": tool_name, "value": out.value if out else None}
