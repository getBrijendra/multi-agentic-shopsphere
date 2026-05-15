import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent          # shopsphere/agentic
load_dotenv(ROOT / ".env")


def _path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (ROOT / p).resolve()


OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

DATAHUB_GMS_URL = os.getenv("DATAHUB_GMS_URL", "http://localhost:8080")
DATAHUB_TOKEN = os.getenv("DATAHUB_TOKEN")

QDRANT_PATH = _path(os.getenv("QDRANT_PATH", "./qdrant_data"))
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "datahub_context")
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")

KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8180")
KEYCLOAK_REALM = os.getenv("KEYCLOAK_REALM", "shopsphere")
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "shopsphere-chat")
OPA_URL = os.getenv("OPA_URL", "http://localhost:8181")

ERP_SQLITE_PATH = _path(os.getenv("ERP_SQLITE_PATH", "../data/erp.db"))
CRM_PG_DSN = os.getenv("CRM_PG_DSN", "postgresql+psycopg2://agent_ro:agent_ro@localhost:5433/crm")
MONGO_URI = os.getenv("MONGO_URI", "mongodb://agent_ro:agent_ro@localhost:27017/?authSource=digital")
MONGO_DB = os.getenv("MONGO_DB", "digital")
S3_ENDPOINT_URL = os.getenv("S3_ENDPOINT_URL") or None
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
S3_BUCKET = os.getenv("S3_BUCKET", "shopsphere-datalake")

# Arcade.dev: agents act as the logged-in user in Slack / Google Sheets (per-user OAuth + tool-call audit).
ARCADE_API_KEY = os.getenv("ARCADE_API_KEY")
ARCADE_SLACK_TOOL = os.getenv("ARCADE_SLACK_TOOL", "Slack.SendMessage")
ARCADE_SHEETS_TOOL = os.getenv("ARCADE_SHEETS_TOOL", "GoogleSheets.CreateOrEditSpreadsheet")
SLACK_DEFAULT_CHANNEL = os.getenv("SLACK_DEFAULT_CHANNEL", "general")

# LangSmith: minimal tracing (structure, SQL, policy decisions; no data rows). Off without a key.
LANGSMITH_API_KEY = os.getenv("LANGSMITH_API_KEY")
LANGSMITH_PROJECT = os.getenv("LANGSMITH_PROJECT", "shopsphere-agentic")

AUDIT_LOG = ROOT / "logs" / "audit.jsonl"
MAX_ROWS = 200
