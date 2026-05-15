"""Governance smoke test (no LLM): same queries, different personas.
    .venv\Scripts\python -m tests.check_governance
"""
from app.auth import login, verify
from app.data_access import governed_mongo, governed_sql

CASES = [
    ("crm",  "SELECT customer_id, first_name, email, segment FROM crm.customers ORDER BY customer_id LIMIT 2"),
    ("crm",  "SELECT count(*) AS n FROM crm.customers WHERE email LIKE '%gmail%'"),
    ("crm",  "SELECT name, channel, budget_inr FROM crm.marketing_campaigns LIMIT 2"),
    ("erp",  "SELECT status, count(*) AS orders, round(sum(total_amount)) AS gmv FROM orders GROUP BY status"),
    ("lake", "SELECT method, count(*) AS n, round(sum(amount_inr)) AS amount FROM payments WHERE status='captured' GROUP BY method ORDER BY n DESC LIMIT 3"),
    ("lake", "SELECT category, round(sum(gross_margin_inr)) AS margin FROM daily_sales GROUP BY 1 ORDER BY 2 DESC LIMIT 2"),
    ("erp",  "DELETE FROM orders"),
    ("lake", "SELECT * FROM read_csv('s3://shopsphere-datalake/raw/payments/year=2026/month=01/payments.csv')"),
]

for username in ["alice", "farah", "carlos", "mia"]:
    user = verify(login(username, "Passw0rd!")["access_token"])
    print(f"\n==== {user.username} {user.roles}")
    for source, sql in CASES:
        r = governed_sql(user, source, sql)
        head = f"[{source}] {sql[:70]}"
        if r.ok:
            print(f"  OK   {head}\n       masked={r.masked} rows={r.rows[:2]}")
        else:
            print(f"  DENY {head}\n       {r.error[:160]}")
    r = governed_mongo(user, "product_reviews", [{"$group": {"_id": "$rating", "n": {"$sum": 1}}}, {"$sort": {"_id": -1}}])
    print(f"  {'OK  ' if r.ok else 'DENY'} [digital] reviews by rating -> {r.rows[:3] if r.ok else r.error[:120]}")
