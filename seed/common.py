"""Shared config + helpers for all seeders.

All connection details come from .env so the same code runs against local
Docker/moto and against real RDS / Atlas / AWS S3.
"""
import os
import random
from pathlib import Path

from dotenv import load_dotenv
from faker import Faker

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

SEED = 42
random.seed(SEED)
fake = Faker("en_IN")      # Indian names, cities, phones
fake_en = Faker("en_US")   # English sentences (en_IN has no text provider -> lorem ipsum)
Faker.seed(SEED)

# Shared ID space -- these keys link records across the four sources.
N_CUSTOMERS = 1000   # Postgres CRM   -> customer_id used by SQLite orders, Mongo reviews/sessions
N_PRODUCTS = 200     # SQLite ERP     -> product_id/sku used by Mongo reviews, S3 daily sales
N_ORDERS = 1500      # SQLite ERP     -> order_id used by S3 payments/shipments/invoices

CUSTOMER_IDS = list(range(1, N_CUSTOMERS + 1))
PRODUCT_IDS = list(range(1, N_PRODUCTS + 1))


def sku(product_id: int) -> str:
    return f"SKU-{product_id:05d}"


def sqlite_path() -> Path:
    p = ROOT / os.getenv("SQLITE_PATH", "data/erp.db")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def pg_dsn() -> str:
    return os.environ["PG_DSN"]


def mongo_db():
    from pymongo import MongoClient
    client = MongoClient(os.environ["MONGO_URI"], serverSelectionTimeoutMS=5000)
    return client[os.getenv("MONGO_DB", "digital")]


def s3_client():
    import boto3
    return boto3.client(
        "s3",
        endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,  # None => real AWS
        region_name=os.getenv("AWS_REGION", "ap-south-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    )


def s3_bucket() -> str:
    return os.getenv("S3_BUCKET", "shopsphere-datalake")
