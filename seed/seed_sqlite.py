"""ERP / Order Management system -> SQLite (data/erp.db)."""
import random
import sqlite3
from datetime import datetime, timedelta

from common import CUSTOMER_IDS, N_ORDERS, PRODUCT_IDS, fake, sku, sqlite_path

DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE categories (
    category_id   INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    parent_group  TEXT NOT NULL
);

CREATE TABLE suppliers (
    supplier_id   INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    contact_email TEXT,
    city          TEXT,
    gstin         TEXT,
    rating        REAL
);

CREATE TABLE warehouses (
    warehouse_id  INTEGER PRIMARY KEY,
    code          TEXT NOT NULL UNIQUE,
    city          TEXT NOT NULL,
    capacity      INTEGER NOT NULL
);

CREATE TABLE products (
    product_id    INTEGER PRIMARY KEY,
    sku           TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    category_id   INTEGER NOT NULL,
    supplier_id   INTEGER NOT NULL,
    unit_cost     NUMERIC(10,2) NOT NULL,
    list_price    NUMERIC(10,2) NOT NULL,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    CONSTRAINT fk_products_category_id FOREIGN KEY (category_id) REFERENCES categories(category_id),
    CONSTRAINT fk_products_supplier_id FOREIGN KEY (supplier_id) REFERENCES suppliers(supplier_id)
);

CREATE TABLE inventory (
    product_id    INTEGER NOT NULL,
    warehouse_id  INTEGER NOT NULL,
    qty_on_hand   INTEGER NOT NULL,
    reorder_level INTEGER NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (product_id, warehouse_id),
    CONSTRAINT fk_inventory_product_id FOREIGN KEY (product_id) REFERENCES products(product_id),
    CONSTRAINT fk_inventory_warehouse_id FOREIGN KEY (warehouse_id) REFERENCES warehouses(warehouse_id)
);

CREATE TABLE orders (
    order_id      INTEGER PRIMARY KEY,
    order_number  TEXT NOT NULL UNIQUE,
    customer_id   INTEGER NOT NULL,          -- lives in CRM (Postgres crm.customers)
    order_date    TEXT NOT NULL,
    status        TEXT NOT NULL,
    channel       TEXT NOT NULL,
    warehouse_id  INTEGER NOT NULL,
    subtotal      NUMERIC(12,2) NOT NULL,
    discount      NUMERIC(12,2) NOT NULL,
    tax           NUMERIC(12,2) NOT NULL,
    total_amount  NUMERIC(12,2) NOT NULL,
    CONSTRAINT fk_orders_warehouse_id FOREIGN KEY (warehouse_id) REFERENCES warehouses(warehouse_id)
);

CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL,
    product_id    INTEGER NOT NULL,
    quantity      INTEGER NOT NULL,
    unit_price    NUMERIC(10,2) NOT NULL,
    line_total    NUMERIC(12,2) NOT NULL,
    CONSTRAINT fk_order_items_order_id FOREIGN KEY (order_id) REFERENCES orders(order_id),
    CONSTRAINT fk_order_items_product_id FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE INDEX ix_orders_customer ON orders(customer_id);
CREATE INDEX ix_order_items_order ON order_items(order_id);
"""

CATEGORIES = [
    ("Smartphones", "Electronics"), ("Laptops", "Electronics"), ("Headphones", "Electronics"),
    ("Smart Watches", "Electronics"), ("Men's Clothing", "Fashion"), ("Women's Clothing", "Fashion"),
    ("Footwear", "Fashion"), ("Kitchen Appliances", "Home"), ("Furniture", "Home"),
    ("Home Decor", "Home"), ("Skincare", "Beauty"), ("Fragrances", "Beauty"),
    ("Books", "Media"), ("Toys", "Kids"), ("Sports Equipment", "Sports"),
]
PRICE_BANDS = {
    "Electronics": (999, 89999), "Fashion": (299, 4999), "Home": (499, 34999),
    "Beauty": (199, 3999), "Media": (149, 1499), "Kids": (299, 5999), "Sports": (399, 14999),
}
ADJ = ["Pro", "Max", "Lite", "Classic", "Ultra", "Eco", "Prime", "Plus", "Air", "Neo"]
WAREHOUSES = [("WH-BLR", "Bengaluru"), ("WH-MUM", "Mumbai"), ("WH-DEL", "Delhi"),
              ("WH-HYD", "Hyderabad"), ("WH-KOL", "Kolkata")]
STATUSES = ["delivered"] * 70 + ["shipped"] * 10 + ["processing"] * 8 + ["cancelled"] * 7 + ["returned"] * 5
CHANNELS = ["web"] * 45 + ["mobile_app"] * 40 + ["store"] * 10 + ["marketplace"] * 5


def main():
    path = sqlite_path()
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(DDL)

    con.executemany("INSERT INTO categories VALUES (?,?,?)",
                    [(i, n, g) for i, (n, g) in enumerate(CATEGORIES, 1)])

    con.executemany("INSERT INTO suppliers VALUES (?,?,?,?,?,?)", [
        (i, fake.company(), fake.company_email(), fake.city(),
         f"{random.randint(10, 37)}{fake.bothify('?????####?#Z#').upper()}",
         round(random.uniform(2.5, 5.0), 1))
        for i in range(1, 31)
    ])

    con.executemany("INSERT INTO warehouses VALUES (?,?,?,?)", [
        (i, code, city, random.choice([5000, 10000, 20000]))
        for i, (code, city) in enumerate(WAREHOUSES, 1)
    ])

    products = []
    for pid in PRODUCT_IDS:
        cat_id = random.randint(1, len(CATEGORIES))
        cat_name, group = CATEGORIES[cat_id - 1]
        lo, hi = PRICE_BANDS[group]
        price = round(random.uniform(lo, hi), -1) - 1          # e.g. 2499
        cost = round(price * random.uniform(0.45, 0.75), 2)
        singular = cat_name[:-2] if cat_name.endswith("ches") else cat_name.rstrip("s")
        name = f"{fake.last_name()} {singular} {random.choice(ADJ)}"
        created = fake.date_time_between(datetime(2024, 1, 1), datetime(2025, 12, 31))
        products.append((pid, sku(pid), name, cat_id, random.randint(1, 30), cost, price,
                         0 if random.random() < 0.05 else 1, created.isoformat(sep=" ")))
    con.executemany("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?)", products)
    price_of = {p[0]: p[6] for p in products}

    now = datetime(2026, 9, 29, 23, 0).isoformat(sep=" ")
    con.executemany("INSERT INTO inventory VALUES (?,?,?,?,?)", [
        (pid, wid, random.randint(0, 500), random.choice([10, 20, 50]), now)
        for pid in PRODUCT_IDS for wid in range(1, 6)
    ])

    # A minority of customers buy most often (realistic skew).
    weights = [random.paretovariate(1.5) for _ in CUSTOMER_IDS]
    start = datetime(2026, 1, 1)
    orders, items, item_id = [], [], 1
    for oid in range(1, N_ORDERS + 1):
        odate = start + timedelta(seconds=random.randint(0, 272 * 86400))
        lines = []
        for pid in random.sample(PRODUCT_IDS, k=random.choices([1, 2, 3, 4, 5], [30, 30, 20, 12, 8])[0]):
            qty = random.choices([1, 2, 3], [80, 15, 5])[0]
            unit = price_of[pid]
            lines.append((item_id, oid, pid, qty, unit, round(unit * qty, 2)))
            item_id += 1
        subtotal = round(sum(l[5] for l in lines), 2)
        discount = round(subtotal * random.choice([0, 0, 0, 0.05, 0.10, 0.15]), 2)
        tax = round((subtotal - discount) * 0.18, 2)
        orders.append((oid, f"SO-2026-{oid:06d}", random.choices(CUSTOMER_IDS, weights)[0],
                       odate.isoformat(sep=" ", timespec="seconds"), random.choice(STATUSES),
                       random.choice(CHANNELS), random.randint(1, 5),
                       subtotal, discount, tax, round(subtotal - discount + tax, 2)))
        items.extend(lines)
    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)", orders)
    con.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", items)
    con.commit()

    for t in ["categories", "suppliers", "warehouses", "products", "inventory", "orders", "order_items"]:
        print(f"  sqlite  {t:<20} {con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>6}")
    con.close()


if __name__ == "__main__":
    main()
