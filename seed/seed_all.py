"""Seed all four sources. ERP (SQLite) first: the other sources reference its orders/products."""
import time

import seed_mongo
import seed_postgres
import seed_s3
import seed_sqlite

STEPS = [
    ("ERP        -> SQLite", seed_sqlite.main),
    ("CRM        -> Postgres", seed_postgres.main),
    ("Digital    -> MongoDB", seed_mongo.main),
    ("Data lake  -> S3", seed_s3.main),
]

if __name__ == "__main__":
    for label, fn in STEPS:
        t = time.time()
        print(f"\n== {label}")
        fn()
        print(f"   done in {time.time() - t:.1f}s")
    print("\nAll sources seeded.")
