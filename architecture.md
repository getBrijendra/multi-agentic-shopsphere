# ShopSphere Architecture

This document has two parts:

1. **Current system**: the local demo as it runs today (four data sources, DataHub, and a governed LangGraph multi-agent assistant).
2. **Target production system**: what the same design looks like when it is hardened, scaled and operated for real users.

All diagrams are Mermaid and render on GitHub, GitLab, and in VS Code (with a Mermaid preview extension).

---

## Part 1: Current system

### 1.1 System context

Everything runs on one Windows machine. Postgres, MongoDB, Keycloak, OPA and DataHub run in Docker. SQLite is a file, moto mocks S3 in memory, and the agent API runs under uvicorn on port 8010.

```mermaid
flowchart LR
    user(["Analyst<br/>browser"])

    subgraph app["Agent API · FastAPI :8010"]
        ui["Chat UI<br/>static/index.html"]
        api["REST API<br/>/api/login · /api/chat · /api/admin/reindex"]
        agentgraph["LangGraph<br/>multi-agent graph"]
        gov["Governed data access<br/>sqlglot guard · OPA · masking · audit"]
    end

    subgraph identity["Identity and policy · Docker"]
        kc["Keycloak :8180<br/>realm shopsphere"]
        opa["OPA :8181<br/>shopsphere_authz.rego + data.json"]
    end

    subgraph meta["Metadata"]
        dh["DataHub GMS :8080<br/>domains · tags · glossary · lineage"]
        qd[("Qdrant local mode<br/>./qdrant_data")]
    end

    subgraph sources["Data sources"]
        erp[("ERP · SQLite<br/>data/erp.db")]
        crm[("CRM · Postgres 16<br/>:5433")]
        dig[("Digital · MongoDB 7<br/>:27017")]
        lake[("Data lake · moto S3<br/>:5000")]
    end

    subgraph ext["External SaaS · optional"]
        llm["OpenAI<br/>gpt-4.1-mini"]
        arcade["Arcade.dev<br/>Slack · Google Sheets"]
        ls["LangSmith<br/>scrubbed traces"]
    end

    user --> ui --> api
    api -- "password grant / JWKS verify" --> kc
    api --> agentgraph
    agentgraph -- "hybrid search" --> qd
    agentgraph --> llm
    agentgraph --> gov
    gov -- "decision" --> opa
    gov --> erp & crm & dig & lake
    agentgraph -- "share action" --> arcade
    agentgraph -. traces .-> ls
    dh -- "indexer.py" --> qd
    agentgraph -- "GraphQL: catalog, lineage" --> dh
```

### 1.2 Components

| Component | Code | Responsibility |
|---|---|---|
| Seeders | [seed/](seed/) | Generate ~10k reproducible records across the four sources |
| DataHub recipes | [datahub/recipes/](datahub/recipes/) | Ingest schemas from all sources, plus ERP → lake lineage |
| Governance loader | [governance/apply_datahub_governance.py](governance/apply_datahub_governance.py) | Push domains, owners, glossary, PII/Confidential tags into DataHub |
| Indexer | [agentic/app/indexer.py](agentic/app/indexer.py), [vectorstore.py](agentic/app/vectorstore.py) | Turn DataHub datasets + glossary into documents; embed with FastEmbed (bge-small dense + BM25 sparse) into Qdrant |
| Catalog | [agentic/app/catalog.py](agentic/app/catalog.py) | GraphQL client for DataHub; `DatasetContext` (columns, tags, domain, lineage) |
| Auth | [agentic/app/auth.py](agentic/app/auth.py) | Keycloak login and JWT verification against JWKS |
| Agents | [agentic/app/agents.py](agentic/app/agents.py) | LangGraph: context → supervisor ⇄ specialists → answer |
| Tools | [agentic/app/tools.py](agentic/app/tools.py) | Catalog tools, SQL/Mongo tools, Slack/Sheets action tools |
| Data access | [agentic/app/data_access.py](agentic/app/data_access.py), [sql_guard.py](agentic/app/sql_guard.py) | Read-only SQL parsing, OPA check, execution, masking |
| Governance | [agentic/app/governance.py](agentic/app/governance.py) | OPA client, value masking, JSONL audit |
| Actions | [agentic/app/actions.py](agentic/app/actions.py) | Arcade.dev calls made as the signed-in user |
| Tracing | [agentic/app/tracing.py](agentic/app/tracing.py) | LangSmith traces with rows and prompt text removed |
| Policy | [agentic/opa/](agentic/opa/) | Rego rules and role → domain/PII/Confidential mapping |

### 1.3 Data sources and cross-source keys

```mermaid
erDiagram
    CRM_CUSTOMERS ||--o{ ERP_ORDERS : "customer_id"
    CRM_CUSTOMERS ||--o{ CRM_SUPPORT_TICKETS : "customer_id"
    CRM_CUSTOMERS ||--|| CRM_LOYALTY_ACCOUNTS : "customer_id"
    CRM_CUSTOMERS ||--o{ MONGO_REVIEWS_SESSIONS_CARTS : "customer_id"
    ERP_PRODUCTS ||--o{ ERP_ORDER_ITEMS : "product_id"
    ERP_PRODUCTS ||--o{ MONGO_REVIEWS_SESSIONS_CARTS : "product_id / sku"
    ERP_ORDERS ||--|{ ERP_ORDER_ITEMS : "order_id"
    ERP_ORDERS ||--o{ S3_PAYMENTS_SHIPMENTS_INVOICES : "order_number"
    ERP_ORDERS ||--o{ CRM_SUPPORT_TICKETS : "order_number"
    ERP_ORDER_ITEMS }o--|| S3_DAILY_SALES : "derived (lineage)"
```

| Domain | Source | Datasets |
|---|---|---|
| operations | SQLite `erp.db` | categories, suppliers, warehouses, products, inventory, orders, order_items |
| customer | Postgres `crm` schema | customers, addresses, loyalty_accounts, support_tickets, marketing_campaigns, campaign_responses |
| digital | MongoDB `digital` | product_reviews, clickstream_sessions, carts |
| finance | S3 `shopsphere-datalake` | `raw/payments` (CSV), `raw/shipments` (JSONL), `curated/daily_sales` (Parquet), `invoices/` (PDF) |

### 1.4 Metadata and indexing pipeline

DataHub is the single source of truth for what data exists and how it is classified. The tags in DataHub drive the OPA decisions at query time.

```mermaid
flowchart LR
    subgraph src["Sources"]
        s1[(SQLite)]
        s2[(Postgres)]
        s3[(MongoDB)]
        s4[(S3)]
    end
    rec["datahub ingest<br/>recipes/*.yml"]
    lin["lineage.yml<br/>ERP → daily_sales"]
    govpy["apply_datahub_governance.py<br/>domains · owners · glossary · PII / Confidential tags"]
    dh["DataHub GMS"]
    idx["app.indexer<br/>or POST /api/admin/reindex"]
    emb["FastEmbed<br/>bge-small-en-v1.5 + BM25"]
    qd[("Qdrant<br/>collection datahub_context")]

    s1 & s2 & s3 & s4 --> rec --> dh
    lin --> dh
    govpy --> dh
    dh -- "GraphQL: datasets, glossary" --> idx --> emb --> qd
```

### 1.5 Agent graph (LangGraph)

The graph is compiled **per request**, so every tool is bound to the authenticated user. The supervisor routes with structured output and stops after `MAX_HOPS = 6`.

```mermaid
flowchart TD
    start([START]) --> ctx["context_agent<br/>Qdrant hybrid search k=7<br/>+ OPA 'query' check per dataset"]
    ctx --> sup{"supervisor<br/>LLM router<br/>Route(next, task, reason)"}

    sup -- "metadata question" --> cat["catalog_agent<br/>search_catalog · get_dataset<br/>get_lineage · glossary"]
    sup -- "ERP" --> erp["erp_agent<br/>run_erp_sql → SQLite"]
    sup -- "CRM" --> crm["crm_agent<br/>run_crm_sql → Postgres"]
    sup -- "Digital" --> dig["digital_agent<br/>run_mongo_aggregate → MongoDB"]
    sup -- "Lake" --> lake["lake_agent<br/>run_lake_sql → DuckDB over S3"]
    sup -- "post / export" --> act["action_agent<br/>post_to_slack · export_to_sheet"]

    cat & erp & crm & dig & lake & act -- "findings" --> sup

    sup -- "FINISH or hop limit" --> ans["answer_agent<br/>answer + Sources + governance notes"]
    ans --> stop([END])
```

### 1.6 One governed data call

Every data tool follows the same path. The database users are read-only as a second line of defence.

```mermaid
sequenceDiagram
    autonumber
    participant A as Specialist agent
    participant G as sql_guard (sqlglot)
    participant D as data_access
    participant O as OPA
    participant S as Source (read-only user)
    participant L as audit.jsonl

    A->>D: governed_sql(user, source, sql)
    D->>G: parse(sql, dialect, known_tables)
    alt not a single SELECT, unknown table, or table function
        G-->>A: SQLRejected
    end
    G-->>D: tables, columns used
    loop each dataset touched
        D->>O: POST /v1/data/shopsphere/authz/decision<br/>{user roles, action: query, dataset domain + tags}
        O-->>D: allow, masked_columns, reason
    end
    alt any dataset denied
        D->>L: denied event
        D-->>A: "Access denied (reason)"
    else allowed
        D->>G: check_masked_usage (no masked column in WHERE / JOIN / GROUP BY)
        D->>S: execute (row limit)
        S-->>D: rows
        D->>D: mask output columns that derive from PII
        D->>L: query event (sql, datasets, row count, masked)
        D-->>A: QueryResult
    end
```

### 1.7 Login and external actions

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant UI as Chat UI
    participant API as FastAPI
    participant KC as Keycloak
    participant AG as action_agent
    participant O as OPA
    participant AR as Arcade.dev
    participant SL as Slack / Google Sheets

    U->>UI: username + password
    UI->>API: POST /api/login
    API->>KC: password grant (demo only)
    KC-->>API: JWT with realm roles
    API-->>UI: access token
    UI->>API: POST /api/chat (Bearer JWT)
    API->>KC: verify signature via JWKS (cached)
    Note over API,AG: graph runs; data agents produce results
    AG->>O: action = share, datasets + columns of the result
    alt result contains PII, or user lacks access
        O-->>AG: deny (no Arcade call is made)
    else allowed
        O-->>AG: allow
        AG->>AR: run tool as user_id = Keycloak username
        alt user has not connected the app yet
            AR-->>AG: authorization URL
            AG-->>U: "Connect app" link
        else token on file
            AR->>SL: post message / create sheet with the user's own OAuth token
            SL-->>AR: ok / sheet link
        end
    end
```

### 1.8 Current limitations

These are fine for a demo but block production use:

| Area | Current state | Why it matters |
|---|---|---|
| Login | Keycloak password grant from the API | Credentials pass through the app; no SSO or MFA |
| Vector store | Qdrant local mode, one process per folder | API cannot scale beyond one process |
| State | Chat history held by the browser; nothing persisted server side | No conversation recovery, no shared history |
| Audit | `logs/audit.jsonl` on local disk | Not tamper-evident, not centralised, lost with the host |
| S3 | moto, in memory, reseeded every start | Data disappears on restart |
| ERP | SQLite file | Single writer, no network access, no replication |
| Secrets | `.env` files with plain-text credentials | Leak risk, no rotation |
| Execution | Synchronous `/api/chat`, the request blocks for the whole graph | Timeouts on long questions; no streaming |
| Ops | PowerShell start/stop scripts on one machine | No HA, no autoscaling, no health-based restart |
| Re-index | Manual (`app.indexer` or admin endpoint) | Catalog changes are not picked up until someone re-indexes |
| Evaluation | Smoke tests only (`tests/check_*.py`) | No regression check for answer quality or policy leaks |

---

## Part 2: Target production system

### 2.1 Design goals

- **Same governance model.** DataHub tags drive OPA; OPA decides; the data layer enforces; DB users stay read-only. Nothing in the policy model changes.
- **Stateless, horizontally scaled API and agent workers.** All state lives in managed stores.
- **Zero trust between components.** mTLS in the mesh, short-lived credentials, secrets from a vault.
- **Event-driven metadata.** A tag change in DataHub reaches the vector index and OPA without anyone running a script.
- **Observable and auditable.** Every question, decision, query and action can be traced end to end and kept immutably.

### 2.2 Target architecture

The example uses AWS names. Each box has a direct equivalent on Azure or GCP (see 2.8).

```mermaid
flowchart TB
    users(["Users<br/>web · Slack · Teams"])

    subgraph edge["Edge"]
        cdn["CDN + WAF<br/>CloudFront · AWS WAF"]
        gw["API Gateway / Ingress<br/>rate limits · JWT validation"]
    end

    subgraph idp["Identity"]
        corp["Corporate IdP<br/>Entra ID / Okta"]
        kc["Keycloak cluster<br/>OIDC broker · Auth Code + PKCE"]
    end

    subgraph k8s["Kubernetes (EKS) · service mesh with mTLS"]
        web["Web app<br/>React SPA"]
        api["Chat API<br/>FastAPI · SSE streaming"]
        q[["Job queue<br/>SQS / Redis Streams"]]
        wrk["Agent workers<br/>LangGraph · autoscaled"]
        opa["OPA sidecars<br/>policy bundles"]
        dal["Data Access Service<br/>sqlglot guard · masking · row limits"]
        idx["Indexer service<br/>DataHub event consumer"]
        evalsvc["Eval + red-team jobs<br/>nightly CronJob"]
    end

    subgraph state["Application state"]
        pg[("App DB · Aurora Postgres<br/>conversations · feedback · jobs")]
        cache[("Redis · ElastiCache<br/>sessions · JWKS · semantic cache")]
        vec[("Qdrant cluster / Qdrant Cloud<br/>datahub_context")]
        ckpt[("LangGraph checkpointer<br/>Postgres")]
    end

    subgraph metadata["Metadata and governance"]
        dh["DataHub<br/>managed or self-hosted on K8s"]
        mcl[["DataHub MCL events<br/>Kafka / MSK"]]
        pii["PII classifier<br/>auto-tagging"]
        bundles[("Policy bundles<br/>git → S3")]
    end

    subgraph data["Enterprise data (read-only agent roles)"]
        rds[("ERP · Aurora MySQL")]
        crm[("CRM · Aurora Postgres")]
        atlas[("Digital · MongoDB Atlas")]
        s3[("Data lake · S3 + Iceberg<br/>Athena / Trino")]
        wh[("Warehouse<br/>Snowflake / Redshift")]
    end

    subgraph ai["Model layer"]
        gwllm["LLM gateway<br/>LiteLLM / Portkey<br/>routing · quotas · fallbacks"]
        llm["LLM providers<br/>Claude · OpenAI · Bedrock"]
        emb["Embedding service<br/>FastEmbed / Bedrock"]
    end

    subgraph obs["Security and operations"]
        vault["Secrets Manager / Vault<br/>dynamic DB credentials"]
        otel["OpenTelemetry → Grafana / Datadog"]
        lsm["LangSmith / Langfuse<br/>scrubbed agent traces"]
        siem["SIEM<br/>OPA decision logs + audit"]
        worm[("Immutable audit<br/>S3 Object Lock")]
    end

    subgraph saas["Actions as the user"]
        arcade["Arcade.dev<br/>per-user OAuth"]
        apps["Slack · Google Workspace<br/>Jira · email"]
    end

    users --> cdn --> gw
    gw --> web
    gw --> api
    web -. "login" .-> kc
    kc <--> corp
    gw -- "JWKS" --> kc

    api --> pg
    api --> cache
    api --> q --> wrk
    wrk --> ckpt
    wrk --> vec
    wrk --> gwllm --> llm
    wrk --> dal
    wrk -- "catalog, lineage" --> dh
    wrk --> arcade --> apps
    wrk --- opa
    dal --- opa
    opa -- "pull" --> bundles

    dal --> rds & crm & atlas & s3 & wh
    dal -. "short-lived creds" .-> vault

    dh --> mcl --> idx --> emb --> vec
    pii --> dh
    data -. "scheduled ingestion" .-> dh

    k8s -. "metrics, logs, traces" .-> otel
    wrk -.-> lsm
    opa -.-> siem
    dal -.-> worm
    worm -.-> siem
```

### 2.3 What changes, component by component

| Layer | Current | Production | Notes |
|---|---|---|---|
| Front end | Static HTML served by FastAPI | React SPA on CDN; also Slack and Teams bots | Streaming tokens and agent steps over SSE |
| Login | Password grant | OIDC Authorization Code + PKCE; Keycloak brokers the corporate IdP | MFA, group → role mapping from the IdP |
| API | Single uvicorn process, sync | Stateless FastAPI pods behind a gateway; questions become jobs | Gateway enforces JWT, rate limits, request size |
| Agent runtime | In-process `graph.invoke` | Worker pool consuming a queue; LangGraph Postgres checkpointer | Resumable runs, human-in-the-loop approval for actions, per-user concurrency limits |
| LLM | Direct OpenAI call | LLM gateway with routing, fallbacks, budgets, prompt caching | Provider-agnostic; cost per user and team |
| Vector store | Qdrant local mode | Qdrant cluster or Qdrant Cloud (or pgvector / OpenSearch) | Multi-replica, snapshots, payload filters per domain |
| Indexing | Manual | Consumes DataHub MetadataChangeLog events from Kafka; incremental upserts | Tag change → re-index the affected dataset in seconds |
| Classification | Tags applied by script | PII classifier (DataHub classification, Presidio, Macie) proposes tags; stewards approve | Approved tags flow straight into policy |
| Policy | OPA container watching a folder | OPA sidecar per pod; signed bundles built in CI from git | Policy unit tests (`opa test`) gate every merge |
| Data access | Library inside the API | Separate Data Access Service with its own identity | Only component with DB credentials; agents never hold them |
| Credentials | Static `agent_ro` passwords | Vault / Secrets Manager dynamic credentials, IAM roles for S3 | Rotated automatically, scoped per source |
| ERP | SQLite | Aurora MySQL (or the real ERP's read replica) | Agents only ever hit replicas |
| Lake | moto + DuckDB | S3 + Iceberg tables, Athena or Trino; DuckDB kept for small reads | Lake Formation row/column filters as a second layer |
| Audit | JSONL file | Structured events → S3 Object Lock (WORM) + SIEM | Keyed by trace ID across API, OPA, DAS, Arcade |
| Observability | LangSmith (optional) | OpenTelemetry for services; LangSmith or Langfuse for agent runs | Same scrubbing rules: no rows, no prompt text |
| Quality | Smoke tests | Golden question set, LLM-as-judge, policy red-team suite in CI and nightly | Blocks releases that leak masked data |
| Deployment | PowerShell scripts | Terraform + Helm, GitOps (Argo CD), blue/green | Separate dev, staging, prod accounts |

### 2.4 Production request flow

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant W as Web app
    participant KC as Keycloak / IdP
    participant GW as API Gateway
    participant API as Chat API
    participant Q as Job queue
    participant WK as Agent worker
    participant V as Qdrant
    participant LG as LLM gateway
    participant DAS as Data Access Service
    participant O as OPA sidecar
    participant DB as Source replica
    participant AU as Audit (WORM + SIEM)

    U->>W: open app
    W->>KC: Auth Code + PKCE (SSO, MFA)
    KC-->>W: access token (short-lived) + refresh token
    W->>GW: POST /v1/conversations/{id}/messages (Bearer)
    GW->>GW: validate JWT, rate limit
    GW->>API: forward with trace ID
    API->>Q: enqueue job {user claims, question, conversation id}
    API-->>W: 202 + SSE stream URL
    Q->>WK: job
    WK->>V: hybrid search, filtered to domains the user can see
    WK->>LG: supervisor routing
    loop each specialist step
        WK->>DAS: governed query (user claims, sql)
        DAS->>O: decision(query)
        O-->>DAS: allow / deny / mask
        DAS->>DB: execute with dynamic read-only credential
        DB-->>DAS: rows
        DAS->>DAS: mask, cap rows
        DAS->>AU: query event
        DAS-->>WK: result
        WK-->>W: SSE: step event (agent, SQL, decision)
    end
    WK->>LG: answer
    WK-->>W: SSE: answer tokens + sources
    WK->>AU: question event
```

### 2.5 Event-driven governance

A data steward changes a tag in DataHub. Within seconds the new classification is in the vector index and in every query decision, with no deploy.

```mermaid
flowchart LR
    steward(["Data steward"]) -- "tag column PII<br/>or approve suggestion" --> dh["DataHub"]
    cls["PII classifier<br/>scheduled scan"] -- "proposed tags" --> dh
    ing["Scheduled ingestion<br/>Airflow / DataHub Actions"] -- "schema changes" --> dh
    dh -- "MetadataChangeLog" --> k[["Kafka topic"]]
    k --> idx["Indexer service"]
    idx -- "upsert dataset doc" --> vec[("Qdrant")]
    k --> cachebust["Catalog cache invalidation"]
    cachebust --> redis[("Redis")]

    git["policy repo<br/>rego + roles"] -- "PR + opa test" --> ci["CI"]
    ci -- "signed bundle" --> b[("S3 bundle bucket")]
    b -- "poll" --> opa["OPA sidecars"]

    opa -- "reads tags at decision time<br/>from the request input" --> dec{"decision"}
    redis --> dec
```

### 2.6 Deployment topology

```mermaid
flowchart TB
    subgraph region["Primary region · ap-south-1"]
        subgraph vpc["VPC"]
            subgraph pub["Public subnets"]
                alb["ALB + WAF"]
            end
            subgraph appnet["Private app subnets · 3 AZs"]
                subgraph eks["EKS cluster"]
                    ns1["ns: chat<br/>web · api · workers<br/>HPA on queue depth"]
                    ns2["ns: data-access<br/>DAS + OPA sidecars"]
                    ns3["ns: metadata<br/>DataHub · indexer"]
                    ns4["ns: identity<br/>Keycloak (3 replicas)"]
                    ns5["ns: platform<br/>Argo CD · OTel collector · external-secrets"]
                end
            end
            subgraph datanet["Private data subnets"]
                aurora[("Aurora Postgres<br/>app DB + checkpoints")]
                redis[("ElastiCache Redis")]
                msk[["MSK Kafka"]]
                os[("OpenSearch<br/>DataHub search")]
            end
        end
        s3[("S3: lake · audit (Object Lock) · bundles")]
        sm["Secrets Manager / Vault"]
    end

    subgraph dr["DR region"]
        replica[("Aurora global replica")]
        s3r[("S3 cross-region replication")]
    end

    qdc[("Qdrant Cloud<br/>private link")]
    atlas[("MongoDB Atlas<br/>private endpoint")]

    alb --> ns1
    ns1 --> ns2
    ns1 --> ns3
    ns1 --> ns4
    ns1 --> aurora & redis & qdc
    ns2 --> atlas & s3
    ns3 --> msk & os
    ns5 -.-> sm
    aurora -.-> replica
    s3 -.-> s3r
```

### 2.7 Security controls

| Threat | Control |
|---|---|
| Prompt injection from data or catalog text | Data is passed as data, never as instructions; tool outputs are delimited; action tools require an explicit user request and an OPA `share` decision; optional human approval step for actions |
| SQL that escapes policy | sqlglot allow-list (single SELECT, known tables, no table functions); masked columns banned from predicates; read-only DB roles; Lake Formation and DB-native row/column security as a second layer |
| Data exfiltration through actions | OPA `share` rule: PII never leaves; destination allow-list per role; size limits; every action audited |
| Token theft | Short-lived access tokens, refresh rotation, token binding to the SPA origin, mTLS inside the cluster |
| Credential leakage | No static DB passwords; Vault dynamic credentials; IRSA for AWS access; secret scanning in CI |
| Over-broad retrieval | Vector search filtered by the user's allowed domains before the LLM sees the context |
| Cost abuse / DoS | Gateway rate limits, per-user token budgets in the LLM gateway, hop and recursion limits in the graph |
| Audit tampering | Append-only S3 Object Lock, events signed and correlated by trace ID, forwarded to the SIEM |
| Sensitive data in traces | Scrubbing in `tracing.py` stays mandatory; trace retention limits; no prompt or row content stored |

### 2.8 Cloud equivalents

| Role | AWS | Azure | GCP | Self-hosted |
|---|---|---|---|---|
| Kubernetes | EKS | AKS | GKE | k3s / OpenShift |
| App DB | Aurora Postgres | Azure Database for PostgreSQL | Cloud SQL / AlloyDB | Postgres + Patroni |
| Cache | ElastiCache | Azure Cache for Redis | Memorystore | Redis / Valkey |
| Event bus | MSK | Event Hubs (Kafka API) | Managed Kafka / Pub/Sub | Kafka / Redpanda |
| Object store | S3 | Blob Storage / ADLS | GCS | MinIO |
| Lake query | Athena | Synapse / Fabric | BigQuery | Trino |
| Secrets | Secrets Manager | Key Vault | Secret Manager | HashiCorp Vault |
| IdP | IAM Identity Center | Entra ID | Cloud Identity | Keycloak |
| LLM | Bedrock | Azure OpenAI / Foundry | Vertex AI | vLLM |

### 2.9 Roadmap

```mermaid
flowchart LR
    p1["Phase 1 · Harden<br/>Auth Code + PKCE<br/>Qdrant server mode<br/>Postgres for history + checkpoints<br/>secrets out of .env<br/>containerise the API"]
    p2["Phase 2 · Scale<br/>job queue + workers<br/>SSE streaming<br/>LLM gateway<br/>Data Access Service split out<br/>Helm + Terraform"]
    p3["Phase 3 · Automate governance<br/>DataHub event-driven indexing<br/>PII auto-classification<br/>OPA bundles from CI<br/>domain-filtered retrieval"]
    p4["Phase 4 · Operate<br/>WORM audit + SIEM<br/>OpenTelemetry dashboards + SLOs<br/>eval and red-team suites in CI<br/>multi-AZ + DR"]
    p5["Phase 5 · Extend<br/>Slack / Teams bots<br/>more sources: warehouse, search, graph<br/>approval workflows for actions<br/>saved reports + scheduled answers"]
    p1 --> p2 --> p3 --> p4 --> p5
```

### 2.10 Suggested SLOs

| Signal | Target |
|---|---|
| Availability of `/v1` API | 99.9% monthly |
| Time to first streamed step | p95 < 2 s |
| Full answer, single-source question | p95 < 15 s |
| Full answer, cross-source question | p95 < 45 s |
| Tag change → enforced in policy and index | < 60 s |
| Policy leak rate on the red-team suite | 0 (release blocker) |
| Audit event loss | 0 |
