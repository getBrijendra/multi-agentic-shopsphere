# ShopSphere Retail: an enterprise demo with data in several kinds of sources

ShopSphere is a fictional Indian omnichannel retailer. Like most enterprises, its data is split across
systems owned by different teams, on different technologies:

| Team / system | Technology (local) | Production equivalent | Data |
|---|---|---|---|
| ERP / Order Management | **SQLite** file `data/erp.db` | MySQL / RDS | categories, suppliers, warehouses, products, inventory, orders, order_items |
| CRM | **Postgres 16** (Docker, `localhost:5433`) | RDS / Aurora Postgres | customers, addresses, loyalty_accounts, support_tickets, marketing_campaigns, campaign_responses |
| Digital / Engagement | **MongoDB 7** (Docker, `localhost:27017`) | MongoDB Atlas | product_reviews, clickstream_sessions, carts (nested documents) |
| Finance / Data Lake | **S3 mock: moto_server** (`localhost:5000`, no Docker) | AWS S3 | payments CSV, shipments JSONL, daily_sales Parquet, invoice PDFs |

These keys link records across the sources:

```
Postgres crm.customers.customer_id ──► SQLite orders.customer_id ──► Mongo reviews/sessions/carts.customer_id
SQLite products.product_id / sku   ──► Mongo product_reviews.product, carts.items.sku
SQLite orders.order_number         ──► S3 payments/shipments/invoices, Postgres support_tickets
SQLite orders + order_items        ──► S3 curated/daily_sales (derived: lineage ERP → lake)
```

## Run it

Run these from `shopsphere/` in PowerShell, using the venv at `..\.venv`:

```powershell
..\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

.\scripts\start.ps1                 # Postgres + Mongo containers, and moto_server in the background
python seed\seed_all.py             # seed all 4 sources (~10k records, reproducible)
python queries\customer_360.py      # one customer's view pulled from all 4 sources
.\scripts\stop.ps1                  # stop  (.\scripts\stop.ps1 -Wipe also deletes the DB volumes)
```

> moto keeps S3 data **in memory**. After a restart, run `python seed\seed_s3.py` again.
> Postgres and MongoDB data survive restarts (Docker volumes).

### Looking at the data
- SQLite: `sqlite3 data\erp.db ".tables"`, or open the file in DB Browser for SQLite or the VS Code SQLite extension
- Postgres: `docker exec -it shopsphere-postgres psql -U crm_user -d crm -c "\dt crm.*"`
- MongoDB: `docker exec -it shopsphere-mongo mongosh -u digital_user -p digital_pass --eval "db.getSiblingDB('digital').getCollectionNames()"`, or MongoDB Compass
- S3: http://127.0.0.1:5000/moto-api/ (dashboard), or
  `aws --endpoint-url http://127.0.0.1:5000 s3 ls s3://shopsphere-datalake --recursive`

## Switching from local to production
The code never hardcodes connection details. Everything comes from `.env`:

| Local `.env` | Production (`.env.prod.example`) |
|---|---|
| `PG_DSN=...@localhost:5433/crm` | RDS endpoint |
| `MONGO_URI=mongodb://...@localhost:27017` | `mongodb+srv://...` Atlas URI |
| `S3_ENDPOINT_URL=http://127.0.0.1:5000` + dummy keys | **Remove** `S3_ENDPOINT_URL`, then use real keys or an IAM role/profile |

boto3 is created with `endpoint_url=os.getenv("S3_ENDPOINT_URL") or None`. When that value is `None`, boto3 talks to real AWS S3.
Other S3 mocks that work the same way: MinIO, LocalStack, Adobe S3Mock.

## DataHub (metadata catalog)
Recipes are in `datahub/recipes/`. By default they write metadata to local JSON files (no DataHub server needed):

```powershell
datahub ingest -c datahub\recipes\sqlite_erp.yml       # 7 tables   (generic sqlalchemy source)
datahub ingest -c datahub\recipes\postgres_crm.yml     # 6 tables
datahub ingest -c datahub\recipes\mongodb_digital.yml  # 3 collections, schema inferred from documents
datahub ingest -c datahub\recipes\s3_datalake.yml      # payments / shipments / daily_sales datasets
datahub ingest -c datahub\recipes\lineage.yml          # lineage: ERP orders/order_items/products -> S3 daily_sales
```

Notes:
- `acryl-datahub` pins SQLAlchemy 1.4, so the Postgres DSN uses the `psycopg2` driver.
- SQLite foreign keys must be **named** table-level constraints. Unnamed ones make the DataHub sqlalchemy source fail.
- On Windows use `127.0.0.1`, not `localhost`, for the moto endpoint. `localhost` tries IPv6 first and each request becomes about 2s slower.

To see the datasets in the DataHub UI, switch each recipe's sink to the commented `datahub-rest` block. Then either
run `datahub docker quickstart` (needs about 8 GB RAM) or point it at a hosted DataHub.

## Other sources you can run locally for a multi-source demo
| Type | Local option | Production |
|---|---|---|
| Relational | Postgres, MySQL, MariaDB, SQL Server (Docker) | RDS, Aurora, Azure SQL |
| Document | MongoDB, FerretDB | Atlas, DocumentDB, Cosmos DB |
| Key-value / cache | Redis / Valkey (Memurai on Windows) | ElastiCache |
| Wide-column | Cassandra, ScyllaDB | Keyspaces, Astra |
| Search | OpenSearch / Elasticsearch | OpenSearch Service, Elastic Cloud |
| Graph | Neo4j Desktop | Neo4j Aura, Neptune |
| Streaming | Redpanda / Kafka | MSK, Confluent Cloud |
| Warehouse / OLAP | DuckDB, ClickHouse | Snowflake, BigQuery, Redshift |
| AWS services | LocalStack / moto (DynamoDB, SQS, SNS...) | AWS |
| Other object stores | Azurite (Azure Blob), fake-gcs-server (GCS) | Azure Blob, GCS |

## Governed multi-agent assistant
[agentic/](agentic/README.md) is a LangGraph multi-agent assistant that answers questions using the DataHub context graph
(indexed into Qdrant with FastEmbed) and the four sources. Identity comes from Keycloak and access policy from OPA, driven by
the PII/Confidential tags and domains stored in DataHub.

## After a reboot: start or stop everything
```powershell
powershell -ExecutionPolicy Bypass -File D:\TechyHutDocs\Demos\shopsphere\scripts\start_all.ps1
powershell -ExecutionPolicy Bypass -File D:\TechyHutDocs\Demos\shopsphere\scripts\stop_all.ps1   # -KeepDataHub to leave DataHub up
```
`start_all.ps1` starts Docker Desktop, DataHub, Postgres + Mongo, Keycloak + OPA, and moto. Moto is in-memory, so the script
reseeds S3 each time. Then it starts the agent API/UI on :8010 and prints a health summary. Services that are already running are left alone.
