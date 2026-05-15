"""Finance / Data Lake -> S3 bucket (moto mock locally, real S3 in prod).

Layout:
  raw/payments/year=2026/month=MM/payments.csv        (payment gateway export)
  raw/shipments/year=2026/month=MM/shipments.jsonl    (logistics partner feed)
  curated/daily_sales/year=2026/month=MM/daily_sales.parquet
  invoices/2026/INV-SO-2026-xxxxxx.pdf                (generated invoice PDFs)
"""
import io
import json
import random
import sqlite3
from datetime import datetime, timedelta

import pandas as pd
from botocore.exceptions import ClientError
from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas

from common import fake, s3_bucket, s3_client, sqlite_path

GATEWAYS = ["razorpay", "payu", "stripe", "cashfree"]
METHODS = ["upi"] * 50 + ["card"] * 25 + ["netbanking"] * 10 + ["wallet"] * 8 + ["cod"] * 7
CARRIERS = ["Delhivery", "BlueDart", "Ekart", "XpressBees", "Shadowfax"]
N_INVOICES = 100


def ensure_bucket(s3, bucket):
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError:
        region = s3.meta.region_name
        kwargs = {} if region == "us-east-1" else {"CreateBucketConfiguration": {"LocationConstraint": region}}
        s3.create_bucket(Bucket=bucket, **kwargs)


def invoice_pdf(order, lines) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A5)
    y = 560
    c.setFont("Helvetica-Bold", 14)
    c.drawString(30, y, "ShopSphere Retail Pvt Ltd - Tax Invoice")
    c.setFont("Helvetica", 9)
    for txt in (f"Invoice: INV-{order['order_number']}", f"Order date: {order['order_date']}",
                f"Customer ID: {order['customer_id']}", ""):
        y -= 16
        c.drawString(30, y, txt)
    for sku_, name, qty, total in lines:
        y -= 14
        c.drawString(30, y, f"{sku_}  {name[:32]:<32}  x{qty}  INR {total:,.2f}")
    y -= 24
    c.drawString(30, y, f"Subtotal INR {order['subtotal']:,.2f}   Discount INR {order['discount']:,.2f}   "
                        f"GST INR {order['tax']:,.2f}")
    y -= 16
    c.setFont("Helvetica-Bold", 11)
    c.drawString(30, y, f"Total INR {order['total_amount']:,.2f}")
    c.showPage()
    c.save()
    return buf.getvalue()


def main():
    s3, bucket = s3_client(), s3_bucket()
    ensure_bucket(s3, bucket)

    con = sqlite3.connect(sqlite_path())
    con.row_factory = sqlite3.Row
    orders = pd.DataFrame([dict(r) for r in con.execute("SELECT * FROM orders")])
    items = pd.read_sql_query("""
        SELECT o.order_date, o.status, c.name AS category, p.sku, p.name, i.order_id,
               i.quantity, i.line_total, p.unit_cost * i.quantity AS cost
        FROM order_items i JOIN orders o USING (order_id)
        JOIN products p USING (product_id) JOIN categories c USING (category_id)""", con)
    con.close()
    orders["order_date"] = pd.to_datetime(orders["order_date"])
    orders["month"] = orders["order_date"].dt.month

    counts = {"payments": 0, "shipments": 0, "daily_sales": 0, "invoices": 0}

    for month, grp in orders.groupby("month"):
        # --- payments (CSV) ---
        pay = []
        for o in grp.itertuples():
            method = random.choice(METHODS)
            status = {"cancelled": "refunded", "returned": "refunded"}.get(o.status, "captured")
            if method != "cod" and random.random() < 0.03:
                status = "failed"
            pay.append({
                "payment_id": f"pay_{fake.bothify('??##??##??##').upper()}",
                "order_number": o.order_number, "customer_id": o.customer_id,
                "gateway": "cod" if method == "cod" else random.choice(GATEWAYS),
                "method": method, "amount_inr": o.total_amount, "currency": "INR", "status": status,
                "paid_at": (o.order_date + timedelta(minutes=random.randint(0, 20))).isoformat(),
                "gateway_fee_inr": 0 if method == "cod" else round(o.total_amount * 0.02, 2),
            })
        key = f"raw/payments/year=2026/month={month:02d}/payments.csv"
        s3.put_object(Bucket=bucket, Key=key, Body=pd.DataFrame(pay).to_csv(index=False).encode(),
                      ContentType="text/csv")
        counts["payments"] += len(pay)

        # --- shipments (JSON Lines) ---
        ship = []
        for o in grp[grp.status.isin(["shipped", "delivered", "returned"])].itertuples():
            dispatched = o.order_date + timedelta(hours=random.randint(6, 48))
            delivered = dispatched + timedelta(days=random.randint(1, 7)) if o.status != "shipped" else None
            ship.append({
                "shipment_id": f"SHP-{o.order_id:07d}", "order_number": o.order_number,
                "carrier": random.choice(CARRIERS), "awb": fake.bothify("##########"),
                "origin_warehouse_id": int(o.warehouse_id),
                "status": {"shipped": "in_transit", "returned": "rto_delivered"}.get(o.status, "delivered"),
                "dispatched_at": dispatched.isoformat(),
                "delivered_at": delivered.isoformat() if delivered else None,
                "weight_kg": round(random.uniform(0.2, 12), 2),
                "tracking": [{"ts": dispatched.isoformat(), "event": "picked_up"},
                             {"ts": (dispatched + timedelta(hours=20)).isoformat(), "event": "in_hub"}],
            })
        key = f"raw/shipments/year=2026/month={month:02d}/shipments.jsonl"
        s3.put_object(Bucket=bucket, Key=key, Body="\n".join(json.dumps(s) for s in ship).encode(),
                      ContentType="application/x-ndjson")
        counts["shipments"] += len(ship)

    # --- curated daily sales (Parquet), derived from ERP -> shows lineage ERP -> lake ---
    items = items[items.status != "cancelled"].copy()
    items["sale_date"] = pd.to_datetime(items["order_date"]).dt.date
    daily = (items.groupby(["sale_date", "category"])
             .agg(orders=("order_id", "nunique"), units=("quantity", "sum"),
                  revenue_inr=("line_total", "sum"), cost_inr=("cost", "sum"))
             .reset_index())
    daily["gross_margin_inr"] = (daily.revenue_inr - daily.cost_inr).round(2)
    daily["sale_date"] = pd.to_datetime(daily["sale_date"])
    for month, grp in daily.groupby(daily.sale_date.dt.month):
        buf = io.BytesIO()
        grp.to_parquet(buf, index=False)
        s3.put_object(Bucket=bucket, Key=f"curated/daily_sales/year=2026/month={month:02d}/daily_sales.parquet",
                      Body=buf.getvalue())
        counts["daily_sales"] += len(grp)

    # --- invoice PDFs for the latest delivered orders ---
    latest = orders[orders.status == "delivered"].nlargest(N_INVOICES, "order_date")
    for o in latest.to_dict("records"):
        lines = items[items.order_id == o["order_id"]][["sku", "name", "quantity", "line_total"]].values.tolist()
        s3.put_object(Bucket=bucket, Key=f"invoices/2026/INV-{o['order_number']}.pdf",
                      Body=invoice_pdf(o, lines), ContentType="application/pdf",
                      Metadata={"order-number": o["order_number"], "customer-id": str(o["customer_id"])})
        counts["invoices"] += 1

    for k, v in counts.items():
        print(f"  s3      {k:<20} {v:>6} {'files' if k == 'invoices' else 'rows'}")
    n_objects = sum(len(p.get("Contents", [])) for p in
                    s3.get_paginator("list_objects_v2").paginate(Bucket=bucket))
    print(f"  s3      bucket {bucket}: {n_objects} objects")


if __name__ == "__main__":
    main()
