"""Customer 360: one customer's view built from four different data sources.

    python queries/customer_360.py --customer-id 42
"""
import argparse
import io
import sqlite3
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "seed"))
from common import mongo_db, pg_dsn, s3_bucket, s3_client, sqlite_path  # noqa: E402


def section(title):
    print(f"\n--- {title} " + "-" * (60 - len(title)))


def main(cid: int):
    # 1. CRM profile (Postgres)
    with create_engine(pg_dsn()).connect() as conn:
        prof = conn.execute(text("""
            SELECT c.customer_id, c.first_name || ' ' || c.last_name AS name, c.email, c.segment,
                   a.city, l.tier, l.points_balance
            FROM crm.customers c
            LEFT JOIN crm.addresses a ON a.customer_id = c.customer_id AND a.is_default
            LEFT JOIN crm.loyalty_accounts l ON l.customer_id = c.customer_id
            WHERE c.customer_id = :cid"""), {"cid": cid}).mappings().first()
        tickets = pd.DataFrame(conn.execute(text(
            "SELECT ticket_id, order_number, category, status, csat_score FROM crm.support_tickets "
            "WHERE customer_id = :cid ORDER BY opened_at"), {"cid": cid}).mappings().all())
    if not prof:
        sys.exit(f"customer {cid} not found in CRM")
    section("CRM profile  [Postgres crm.customers]")
    for k, v in prof.items():
        print(f"  {k:<15} {v}")

    # 2. Orders (SQLite ERP)
    con = sqlite3.connect(sqlite_path())
    orders = pd.read_sql_query(
        "SELECT order_number, order_date, status, channel, total_amount FROM orders "
        "WHERE customer_id = ? ORDER BY order_date", con, params=(cid,))
    con.close()
    section(f"Orders ({len(orders)})  [SQLite erp.orders]")
    print(orders.to_string(index=False) if len(orders) else "  none")

    # 3. Payments (S3 CSV) -- scan monthly partitions, keep this customer's rows
    s3, bucket = s3_client(), s3_bucket()
    frames = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="raw/payments/"):
        for obj in page.get("Contents", []):
            body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
            df = pd.read_csv(io.BytesIO(body))
            frames.append(df[df.customer_id == cid])
    payments = pd.concat(frames) if frames else pd.DataFrame()
    section(f"Payments ({len(payments)})  [S3 raw/payments/*.csv]")
    if len(payments):
        print(payments[["order_number", "method", "gateway", "amount_inr", "status"]].to_string(index=False))

    # 4. Reviews + sessions (MongoDB)
    db = mongo_db()
    reviews = list(db.product_reviews.find({"customer_id": cid},
                                           {"_id": 0, "product.name": 1, "rating": 1, "title": 1}))
    section(f"Reviews ({len(reviews)})  [MongoDB digital.product_reviews]")
    for r in reviews:
        print(f"  {'*' * r['rating']:<5} {r['product']['name']}: {r['title']}")
    n_sessions = db.clickstream_sessions.count_documents({"customer_id": cid})
    carts = db.carts.count_documents({"customer_id": cid, "status": "abandoned"})
    section("Engagement  [MongoDB digital.clickstream_sessions / carts]")
    print(f"  sessions (Jul-Sep): {n_sessions}   abandoned carts: {carts}")

    section(f"Support tickets ({len(tickets)})  [Postgres crm.support_tickets]")
    print(tickets.to_string(index=False) if len(tickets) else "  none")

    # Summary that needs all sources together
    section("360 summary")
    paid = payments[payments.status == "captured"].amount_inr.sum() if len(payments) else 0
    print(f"  lifetime value (captured payments): INR {paid:,.2f}")
    print(f"  avg review rating: {sum(r['rating'] for r in reviews) / len(reviews):.1f}" if reviews
          else "  avg review rating: n/a")
    print(f"  open tickets: {int((tickets.status.isin(['open', 'in_progress'])).sum()) if len(tickets) else 0}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--customer-id", type=int, default=None)
    args = ap.parse_args()
    cid = args.customer_id
    if cid is None:  # pick the customer with the most orders
        con = sqlite3.connect(sqlite_path())
        cid = con.execute("SELECT customer_id FROM orders GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1").fetchone()[0]
        con.close()
    main(cid)
