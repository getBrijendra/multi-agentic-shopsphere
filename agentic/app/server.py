"""FastAPI backend + chat UI.

    .venv\\Scripts\\uvicorn app.server:app --port 8010
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .auth import AuthError, User, login, verify
from .catalog import get_catalog

app = FastAPI(title="ShopSphere Data Assistant")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

PERSONAS = [
    {"username": "alice", "role": "data_admin", "desc": "All domains, PII + Confidential"},
    {"username": "farah", "role": "finance_analyst", "desc": "Finance + Operations, Confidential, no PII"},
    {"username": "carlos", "role": "crm_analyst", "desc": "Customer + Digital, PII, no Confidential"},
    {"username": "sam", "role": "support_agent", "desc": "Customer + Operations, PII, no Confidential"},
    {"username": "mia", "role": "marketing_intern", "desc": "Digital + Customer, no PII, no Confidential"},
]


class LoginIn(BaseModel):
    username: str
    password: str


class ChatIn(BaseModel):
    question: str
    history: list[dict] = []


def current_user(authorization: str = Header(default="")) -> User:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    try:
        return verify(authorization.split(" ", 1)[1])
    except AuthError as e:
        raise HTTPException(401, str(e)) from e


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/personas")
def personas():
    return {"personas": PERSONAS, "password_hint": "Passw0rd!"}


@app.post("/api/login")
def do_login(body: LoginIn):
    try:
        tok = login(body.username, body.password)
    except AuthError as e:
        raise HTTPException(401, str(e)) from e
    user = verify(tok["access_token"])
    return {"access_token": tok["access_token"], "expires_in": tok["expires_in"], "user": user.__dict__}


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return user.__dict__


@app.post("/api/chat")
def chat(body: ChatIn, user: User = Depends(current_user)):
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "OPENAI_API_KEY is not set in shopsphere/agentic/.env")
    from .agents import ask       # imported lazily so the UI/login work without an LLM key
    return ask(user, body.question, body.history)


@app.post("/api/admin/reindex")
def reindex(user: User = Depends(current_user)):
    """Re-read the DataHub context graph and rebuild the Qdrant index (data_admin only).
    Qdrant local mode allows one process per folder, so re-index through the running server."""
    if "data_admin" not in user.roles:
        raise HTTPException(403, "Only data_admin may re-index the context graph.")
    from .indexer import build_documents
    from .vectorstore import rebuild
    docs = build_documents()
    return {"indexed": rebuild(docs), "datasets": len(get_catalog().datasets)}


@app.get("/api/health")
def health():
    checks = {}
    for name, url in {"datahub": f"{config.DATAHUB_GMS_URL}/config",
                      "keycloak": f"{config.KEYCLOAK_URL}/realms/{config.KEYCLOAK_REALM}",
                      "opa": f"{config.OPA_URL}/health",
                      "s3": config.S3_ENDPOINT_URL or "https://s3.amazonaws.com"}.items():
        try:
            checks[name] = httpx.get(url, timeout=3).status_code < 500
        except httpx.HTTPError:
            checks[name] = False
    checks["qdrant_index"] = (config.QDRANT_PATH / "collection" / config.QDRANT_COLLECTION).exists()
    checks["openai_key"] = bool(os.getenv("OPENAI_API_KEY"))
    try:
        checks["catalog_datasets"] = len(get_catalog().datasets)
    except Exception:  # noqa: BLE001
        checks["catalog_datasets"] = 0
    return checks
