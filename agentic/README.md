# ShopSphere Data Assistant: governed multi-agent Q&A over the DataHub context graph

Users ask questions in natural language. LangGraph agents answer them using **context from DataHub**
(schemas, descriptions, glossary, owners, domains, PII/Confidential tags, lineage), indexed into
**Qdrant (local mode)** with **FastEmbed**. Where needed, the agents also query the actual data in all four
sources. **Keycloak** handles identity, and **OPA** policies decide what each user may see, based on the
governance tags stored in DataHub.

```
Browser (FastAPI chat UI, :8010) ── login ──► Keycloak (:8180) ─► signed JWT with realm roles
   │ Bearer JWT
   ▼
FastAPI  ── verify JWT (JWKS) ──► LangGraph
                                   context_agent  : Qdrant hybrid search (bge-small + BM25) over the DataHub
                                                    context graph, plus an OPA access check per dataset
                                   supervisor     : LLM router (structured output)
                                   catalog_agent  : search_catalog / get_dataset / get_lineage / glossary
                                   erp_agent      : run_erp_sql      → SQLite (read-only URI)
                                   crm_agent      : run_crm_sql      → Postgres (agent_ro role, read-only)
                                   digital_agent  : run_mongo_aggregate → MongoDB (agent_ro, read role)
                                   lake_agent     : run_lake_sql     → DuckDB views over S3 (moto / AWS)
                                   action_agent   : post_to_slack / export_to_sheet → Arcade.dev, as the user
                                   answer_agent   : final answer, with sources and governance notes
   every data tool:  sqlglot guard ─► OPA decision (/v1/data/shopsphere/authz/decision) ─► run ─► mask ─► audit
   every action:     OPA "share" decision ─► Arcade (user's own Slack/Google OAuth token) ─► audit
   whole request:    LangSmith trace (run tree, SQL, decisions, counts; no rows or LLM text)
```

## Governance model
| Layer | What it does | Where |
|---|---|---|
| Identity | Users and realm roles, OIDC tokens | Keycloak realm `shopsphere` ([keycloak/shopsphere-realm.json](keycloak/shopsphere-realm.json)) |
| Governance metadata | Domains, owners, glossary, `PII`/`Confidential` tags on datasets and columns | DataHub ([../governance/apply_datahub_governance.py](../governance/apply_datahub_governance.py)) |
| Policy | Role → domains, PII clearance, Confidential clearance | OPA Rego ([opa/shopsphere_authz.rego](opa/shopsphere_authz.rego)) + [opa/data.json](opa/data.json) |
| Enforcement | Deny datasets, mask columns, stop indirect use of masked columns, read-only SQL, no table functions | [app/data_access.py](app/data_access.py), [app/sql_guard.py](app/sql_guard.py) |
| Defence in depth | Read-only DB users (`agent_ro` in Postgres and Mongo), SQLite opened `mode=ro` | the databases |
| Agent auth (external apps) | Per-user OAuth for Slack / Google Sheets; agents act as the signed-in user, never a shared bot | Arcade.dev ([app/actions.py](app/actions.py)), `user_id` = Keycloak username |
| Sharing policy | What may leave ShopSphere: query access required, and **PII is never shared** (even for PII-cleared roles) | OPA `action == "share"` |
| Audit | Every question, OPA decision, query and external action | `logs/audit.jsonl`, OPA decision logs (`docker logs shopsphere-opa`), Arcade dashboard |
| Tracing | Minimal LangSmith traces, scrubbed of data rows and prompt/answer text | [app/tracing.py](app/tracing.py) |

**Personas** (password `Passw0rd!`):

| User | Role | Domains | PII | Confidential |
|---|---|---|---|---|
| alice | data_admin | all | ✔ | ✔ |
| farah | finance_analyst | finance, operations | ✘ | ✔ |
| carlos | crm_analyst | customer, digital | ✔ | ✘ |
| sam | support_agent | customer, operations | ✔ | ✘ |
| mia | marketing_intern | digital, customer | ✘ | ✘ |

Catalog metadata (what exists, definitions, lineage) is visible to everyone. Data access is governed.
To change who can see what, edit a tag in DataHub or a role in `opa/data.json`. OPA reloads policies automatically, and
DataHub changes apply after a re-index. No code changes are needed.

## Run
Prerequisites: the ShopSphere sources are running and seeded (`..\scripts\start.ps1`, `python seed\seed_all.py`),
the DataHub quickstart is running, and the metadata has been ingested (see `..\README.md`).

```powershell
cd shopsphere\agentic
docker compose up -d --wait                     # Keycloak (:8180, admin/admin) + OPA (:8181)
..\..\.venv\Scripts\python ..\governance\apply_datahub_governance.py   # domains/tags/glossary → DataHub

python -m venv .venv; .venv\Scripts\pip install -r requirements.txt
copy .env.example .env                          # then set OPENAI_API_KEY (and OPENAI_MODEL if you like)
.venv\Scripts\python -m app.indexer             # DataHub context graph → Qdrant (./qdrant_data)
.venv\Scripts\python -m tests.check_governance  # policy smoke test (no LLM needed)
.venv\Scripts\uvicorn app.server:app --port 8010
```
Open http://localhost:8010, sign in as a persona and ask. The right-hand panel shows each agent step, the SQL or
pipeline it ran, and the OPA decision for every dataset.

Read-only DB users for the agents (created once; `seed_postgres.py` re-grants them after a reseed):
```powershell
docker exec -i shopsphere-postgres psql -U crm_user -d crm -c "CREATE ROLE agent_ro LOGIN PASSWORD 'agent_ro'; ALTER ROLE agent_ro SET default_transaction_read_only=on; GRANT USAGE ON SCHEMA crm TO agent_ro; GRANT SELECT ON ALL TABLES IN SCHEMA crm TO agent_ro;"
docker exec shopsphere-mongo mongosh -u digital_user -p digital_pass --authenticationDatabase admin --eval "db.getSiblingDB('digital').createUser({user:'agent_ro',pwd:'agent_ro',roles:[{role:'read',db:'digital'}]})"
```

> Qdrant local mode allows **one process per folder**. While the server is running, re-index with
> `POST /api/admin/reindex` (data_admin only) instead of running `app.indexer`.

## Questions that show off governance
Ask the same question as different personas:
- "Show the top 5 customers by number of orders, with their name and email". Alice sees everything. Mia gets masked
  names and emails. Farah is denied CRM data, so she only gets ERP order counts.
- "What was gross margin by category in Q2 2026?". Allowed for Farah and Alice. For Carlos and Mia, `daily_sales` is Finance and Confidential, so it's denied.
- "How is daily_sales built?". Lineage from the DataHub graph, available to everyone.
- "How many customers use gmail?" as Mia. Rejected, because `email` is PII and can't be used in filters.

## Moving to production
- Keycloak: switch the demo password grant for Authorization Code + PKCE in the browser, then point at your corporate IdP.
- OPA: run it as a sidecar and load policies from bundles (git or S3). Ship decision logs to your SIEM.
- DataHub: use a token (`DATAHUB_TOKEN`) and propagate tags automatically (classification or PII detection).
- Data: the same `.env` switch as the rest of the demo (RDS, Atlas, real S3). Keep agent credentials read-only.
- Qdrant: server or cloud mode (`QdrantClient(url=...)`) when more than one process needs the index.

## External actions (Arcade.dev) and tracing (LangSmith)
Both are optional. Without the keys, the app behaves exactly as before.

1. Set `ARCADE_API_KEY` in `.env` (and `SLACK_DEFAULT_CHANNEL` if you like). Set `LANGSMITH_API_KEY` for tracing.
2. The first time a persona asks to post or export, the answer shows a **Connect app** link. Open it, approve
   the OAuth consent for that persona's Slack/Google account, then ask again. Arcade stores the token per user.

Demo prompts:
- farah: "Monthly net revenue for Q2 from payments. Post it to #finance." OPA allows the share (no PII; she
  has Confidential clearance), and the message is posted from her Slack account.
- carlos: "Loyalty tier counts by segment. Export to a Google Sheet called Loyalty mix." A new sheet appears
  in his Drive.
- carlos: "Top 20 customers with name and email. Export to a sheet." The query works (he has PII clearance),
  but the export is **denied by OPA**: PII never leaves ShopSphere. No Arcade call is made.
- mia: "Post the Q2 payment totals to Slack." Denied: payments are outside her domains.

Arcade tool names are configurable (`ARCADE_SLACK_TOOL`, `ARCADE_SHEETS_TOOL`) in case the toolkits change.
