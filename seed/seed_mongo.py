"""Digital / Engagement platform -> MongoDB (db `digital`)."""
import random
import sqlite3
from datetime import datetime, timedelta

from pymongo import ASCENDING

from common import CUSTOMER_IDS, PRODUCT_IDS, fake, fake_en, mongo_db, sku, sqlite_path

PROS = ["great battery", "value for money", "fast delivery", "good build quality", "comfortable",
        "looks premium", "easy to use", "accurate size", "good packaging", "lightweight"]
CONS = ["average packaging", "runs small", "heats up", "costly", "delivery delayed",
        "colour differs", "flimsy", "short cable", "no manual", "noisy"]
PAGES = ["home", "search", "category", "product", "cart", "checkout", "account", "offers"]
DEVICES = [("mobile", "Android"), ("mobile", "iOS"), ("desktop", "Windows"), ("desktop", "macOS"), ("tablet", "iPadOS")]
SOURCES = ["organic", "google_ads", "instagram", "email", "whatsapp", "direct", "affiliate"]


def main():
    db = mongo_db()
    for c in ("product_reviews", "clickstream_sessions", "carts"):
        db.drop_collection(c)

    con = sqlite3.connect(sqlite_path())
    products = {pid: (s, name, float(price)) for pid, s, name, price in
                con.execute("SELECT product_id, sku, name, list_price FROM products")}
    purchases = con.execute("""
        SELECT o.order_number, o.customer_id, o.order_date, i.product_id
        FROM orders o JOIN order_items i USING (order_id)
        WHERE o.status IN ('delivered', 'returned')""").fetchall()
    con.close()

    # --- product_reviews: verified reviews for real purchases (nested sub-docs) ---
    reviews = []
    for onum, cid, odate, pid in random.sample(purchases, k=min(1200, len(purchases))):
        rating = random.choices([1, 2, 3, 4, 5], [6, 8, 16, 35, 35])[0]
        created = datetime.fromisoformat(odate) + timedelta(days=random.randint(3, 30))
        reviews.append({
            "product": {"product_id": pid, "sku": products[pid][0], "name": products[pid][1]},
            "customer_id": cid,
            "order_number": onum,
            "rating": rating,
            "title": fake_en.sentence(nb_words=4).rstrip("."),
            "body": fake_en.paragraph(nb_sentences=3),
            "pros": random.sample(PROS, k=random.randint(0, 3)) if rating >= 3 else [],
            "cons": random.sample(CONS, k=random.randint(0, 3)) if rating <= 3 else [],
            "verified_purchase": True,
            "helpful_votes": random.randint(0, 120),
            "images": [f"s3://shopsphere-datalake/media/reviews/{onum}-{i}.jpg"
                       for i in range(random.choice([0, 0, 0, 1, 2]))],
            "moderation": {"status": random.choices(["approved", "pending", "rejected"], [90, 7, 3])[0],
                           "checked_by": "auto-moderator-v2"},
            "created_at": created,
        })
    db.product_reviews.insert_many(reviews)

    # --- clickstream_sessions: one doc per session with an embedded event array ---
    sessions = []
    for n in range(1, 1001):
        start = fake.date_time_between(datetime(2026, 7, 1), datetime(2026, 9, 29))
        device, os_ = random.choice(DEVICES)
        events, t = [], start
        for _ in range(random.randint(2, 15)):
            page = random.choice(PAGES)
            ev = {"ts": t, "type": "page_view", "page": page}
            if page == "product":
                ev["sku"] = sku(random.choice(PRODUCT_IDS))
                if random.random() < 0.3:
                    events.append(ev)
                    ev = {"ts": t + timedelta(seconds=5), "type": "add_to_cart", "sku": ev["sku"]}
            elif page == "search":
                ev["query"] = fake_en.word()
            events.append(ev)
            t += timedelta(seconds=random.randint(5, 180))
        sessions.append({
            "session_id": f"sess-{n:07d}",
            "customer_id": random.choice(CUSTOMER_IDS) if random.random() < 0.7 else None,  # None = anonymous
            "device": {"type": device, "os": os_, "app_version": "5.2.1" if device != "desktop" else None},
            "traffic_source": random.choice(SOURCES),
            "geo": {"city": fake.city(), "country": "IN"},
            "started_at": start,
            "ended_at": t,
            "converted": any(e["page"] == "checkout" for e in events if e["type"] == "page_view"),
            "events": events,
        })
    db.clickstream_sessions.insert_many(sessions)

    # --- carts: abandoned / active carts ---
    carts = []
    for n in range(1, 301):
        lines = [{"sku": products[p][0], "product_id": p, "qty": random.randint(1, 2),
                  "price": products[p][2]} for p in random.sample(PRODUCT_IDS, random.randint(1, 4))]
        updated = fake.date_time_between(datetime(2026, 8, 1), datetime(2026, 9, 29))
        carts.append({"cart_id": f"cart-{n:06d}", "customer_id": random.choice(CUSTOMER_IDS),
                      "status": random.choices(["abandoned", "active"], [75, 25])[0],
                      "items": lines, "cart_value": round(sum(l["qty"] * l["price"] for l in lines), 2),
                      "reminder_sent": random.random() < 0.5, "updated_at": updated})
    db.carts.insert_many(carts)

    db.product_reviews.create_index([("product.product_id", ASCENDING)])
    db.product_reviews.create_index([("customer_id", ASCENDING)])
    db.clickstream_sessions.create_index([("customer_id", ASCENDING)])
    db.carts.create_index([("customer_id", ASCENDING)])

    for c in ("product_reviews", "clickstream_sessions", "carts"):
        print(f"  mongo   {c:<20} {db[c].count_documents({}):>6}")


if __name__ == "__main__":
    main()
