"""Policy enforcement point: asks OPA for a decision on every dataset access, masks values,
and writes an append-only audit log."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field

import httpx

from . import config
from .auth import User
from .catalog import DatasetContext


@dataclass
class Decision:
    dataset: str
    allow: bool
    reason: str
    masked_columns: list[str] = field(default_factory=list)


def _resource(ds: DatasetContext) -> dict:
    return {"urn": ds.urn, "name": ds.key, "domain": ds.domain, "tags": ds.tags,
            "columns": [{"name": c.name, "tags": c.tags} for c in ds.columns if c.tags]}


def authorize(user: User, action: str, ds: DatasetContext, extra: dict | None = None) -> Decision:
    """extra: action-specific input, e.g. {"target": "slack", "output": [...]} for action="share"."""
    payload = {"input": {"user": user.as_policy_input(), "action": action, "resource": _resource(ds), **(extra or {})}}
    try:
        r = httpx.post(f"{config.OPA_URL}/v1/data/shopsphere/authz/decision", json=payload, timeout=10)
        r.raise_for_status()
        res = r.json().get("result") or {}
    except httpx.HTTPError as e:                      # fail closed
        res = {"allow": False, "reason": f"Policy service unavailable ({e.__class__.__name__}); access denied."}
    d = Decision(dataset=ds.key, allow=bool(res.get("allow")), reason=res.get("reason", ""),
                 masked_columns=list(res.get("masked_columns") or []))
    audit(user, "authorize", {"action": action, **asdict(d)})
    return d


def mask_value(v) -> str:
    if v is None:
        return None
    s = str(v)
    if "@" in s:
        local, _, dom = s.partition("@")
        return f"{local[:1]}***@{dom}"
    return "***" if len(s) <= 4 else f"{s[:1]}***{s[-1:]}"


def mask_rows(rows: list[dict], masked: set[str]) -> list[dict]:
    if not masked:
        return rows
    return [{k: (mask_value(v) if k in masked else v) for k, v in row.items()} for row in rows]


def audit(user: User | None, event: str, detail: dict):
    config.AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": user.username if user else None,
           "roles": user.roles if user else None, "event": event, **detail}
    with open(config.AUDIT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")
