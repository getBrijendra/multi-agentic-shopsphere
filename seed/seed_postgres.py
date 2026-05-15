"""CRM system -> Postgres (schema `crm`)."""
import random
import sqlite3
from datetime import datetime, timedelta

from sqlalchemy import create_engine, text

from common import CUSTOMER_IDS, fake, fake_en, pg_dsn, sqlite_path

DDL = """
DROP SCHEMA IF EXISTS crm CASCADE;
CREATE SCHEMA crm;

CREATE TABLE crm.customers (
    customer_id     INTEGER PRIMARY KEY,
    first_name      VARCHAR(60)  NOT NULL,
    last_name       VARCHAR(60)  NOT NULL,
    email           VARCHAR(120) NOT NULL UNIQUE,
    phone           VARCHAR(20),
    gender          CHAR(1),
    date_of_birth   DATE,
    segment         VARCHAR(20)  NOT NULL,
    marketing_opt_in BOOLEAN     NOT NULL,
    created_at      TIMESTAMPTZ  NOT NULL
);

CREATE TABLE crm.addresses (
    address_id      SERIAL PRIMARY KEY,
    customer_id     INTEGER NOT NULL REFERENCES crm.customers(customer_id),
    address_type    VARCHAR(10) NOT NULL,      -- shipping / billing
    line1           VARCHAR(200) NOT NULL,
    city            VARCHAR(80)  NOT NULL,
    state           VARCHAR(80)  NOT NULL,
    postcode        VARCHAR(10)  NOT NULL,
    is_default      BOOLEAN NOT NULL
);

CREATE TABLE crm.loyalty_accounts (
    loyalty_id      SERIAL PRIMARY KEY,
    customer_id     INTEGER NOT NULL UNIQUE REFERENCES crm.customers(customer_id),
    tier            VARCHAR(10) NOT NULL,      -- Bronze / Silver / Gold / Platinum
    points_balance  INTEGER NOT NULL,
    lifetime_points INTEGER NOT NULL,
    enrolled_on     DATE NOT NULL
);

CREATE TABLE crm.support_tickets (
    ticket_id       SERIAL PRIMARY KEY,
    customer_id     INTEGER NOT NULL REFERENCES crm.customers(customer_id),
    order_number    VARCHAR(20),               -- references ERP (SQLite) orders.order_number
    category        VARCHAR(30) NOT NULL,
    priority        VARCHAR(10) NOT NULL,
    status          VARCHAR(15) NOT NULL,
    subject         VARCHAR(200) NOT NULL,
    opened_at       TIMESTAMPTZ NOT NULL,
    resolved_at     TIMESTAMPTZ,
    csat_score      SMALLINT
);

CREATE TABLE crm.marketing_campaigns (
    campaign_id     INTEGER PRIMARY KEY,
    name            VARCHAR(100) NOT NULL,
    channel         VARCHAR(20)  NOT NULL,
    start_date      DATE NOT NULL,
    end_date        DATE NOT NULL,
    budget_inr      NUMERIC(12,2) NOT NULL
);

CREATE TABLE crm.campaign_responses (
    response_id     SERIAL PRIMARY KEY,
    campaign_id     INTEGER NOT NULL REFERENCES crm.marketing_campaigns(campaign_id),
    customer_id     INTEGER NOT NULL REFERENCES crm.customers(customer_id),
    response        VARCHAR(15) NOT NULL,      -- sent / opened / clicked / converted / unsubscribed
    responded_at    TIMESTAMPTZ NOT NULL
);
"""

SEGMENTS = ["new"] * 25 + ["regular"] * 45 + ["vip"] * 10 + ["at_risk"] * 15 + ["churned"] * 5
TIERS = ["Bronze"] * 50 + ["Silver"] * 30 + ["Gold"] * 15 + ["Platinum"] * 5
TICKET_CATS = ["delivery_delay", "damaged_item", "refund", "wrong_item", "payment_issue", "account", "other"]
CAMPAIGNS = [
    ("New Year Mega Sale", "email"), ("Republic Day Deals", "push"), ("Holi Colours Fest", "sms"),
    ("Summer Clearance", "email"), ("Monsoon Madness", "push"), ("Back to School", "email"),
    ("Independence Day Sale", "sms"), ("Onam Specials", "whatsapp"), ("Big Festive Days", "email"),
    ("Loyalty Double Points", "whatsapp"),
]


def main():
    engine = create_engine(pg_dsn())

    # Orders per customer from the ERP, so tickets reference real orders.
    con = sqlite3.connect(sqlite_path())
    orders_by_cust = {}
    for cid, onum in con.execute("SELECT customer_id, order_number FROM orders"):
        orders_by_cust.setdefault(cid, []).append(onum)
    con.close()

    customers, addresses, loyalty = [], [], []
    for cid in CUSTOMER_IDS:
        g = random.choice("MF")
        first = fake.first_name_male() if g == "M" else fake.first_name_female()
        last = fake.last_name()
        created = fake.date_time_between(datetime(2022, 1, 1), datetime(2026, 8, 31))
        customers.append(dict(
            customer_id=cid, first_name=first, last_name=last,
            email=f"{first}.{last}.{cid}@{fake.free_email_domain()}".lower(),
            phone=fake.phone_number(), gender=g,
            date_of_birth=fake.date_of_birth(minimum_age=18, maximum_age=70),
            segment=random.choice(SEGMENTS), marketing_opt_in=random.random() < 0.7,
            created_at=created.isoformat() + "+05:30"))
        city, state = fake.city(), fake.state()
        addresses.append(dict(customer_id=cid, address_type="shipping", line1=fake.street_address(),
                              city=city, state=state, postcode=fake.postcode(), is_default=True))
        if random.random() < 0.3:
            addresses.append(dict(customer_id=cid, address_type="billing", line1=fake.street_address(),
                                  city=fake.city(), state=fake.state(), postcode=fake.postcode(),
                                  is_default=False))
        if random.random() < 0.6:
            life = random.randint(100, 60000)
            loyalty.append(dict(customer_id=cid, tier=random.choice(TIERS),
                                points_balance=random.randint(0, life), lifetime_points=life,
                                enrolled_on=created.date() + timedelta(days=random.randint(0, 90))))

    tickets = []
    for _ in range(400):
        cid = random.choice(list(orders_by_cust))
        opened = fake.date_time_between(datetime(2026, 1, 5), datetime(2026, 9, 29))
        status = random.choices(["open", "in_progress", "resolved", "closed"], [10, 10, 40, 40])[0]
        resolved = opened + timedelta(hours=random.randint(1, 120)) if status in ("resolved", "closed") else None
        cat = random.choice(TICKET_CATS)
        tickets.append(dict(
            customer_id=cid,
            order_number=random.choice(orders_by_cust[cid]) if cat != "account" else None,
            category=cat, priority=random.choice(["low", "medium", "high", "urgent"]),
            status=status, subject=f"{cat.replace('_', ' ').title()}: {fake_en.sentence(nb_words=5)}",
            opened_at=opened.isoformat() + "+05:30",
            resolved_at=resolved.isoformat() + "+05:30" if resolved else None,
            csat_score=random.randint(1, 5) if resolved else None))

    campaigns, responses = [], []
    for i, (name, ch) in enumerate(CAMPAIGNS, 1):
        start = datetime(2026, 1, 1) + timedelta(days=(i - 1) * 26)
        campaigns.append(dict(campaign_id=i, name=name, channel=ch, start_date=start.date(),
                              end_date=(start + timedelta(days=random.randint(5, 14))).date(),
                              budget_inr=random.choice([150000, 250000, 500000, 1000000])))
        for cid in random.sample(CUSTOMER_IDS, 80):
            responses.append(dict(
                campaign_id=i, customer_id=cid,
                response=random.choices(["sent", "opened", "clicked", "converted", "unsubscribed"],
                                        [35, 30, 20, 12, 3])[0],
                responded_at=(start + timedelta(hours=random.randint(1, 240))).isoformat() + "+05:30"))

    def insert(conn, table, rows):
        cols = list(rows[0])
        conn.execute(text(f"INSERT INTO crm.{table} ({', '.join(cols)}) "
                          f"VALUES ({', '.join(':' + c for c in cols)})"), rows)

    with engine.begin() as conn:
        conn.exec_driver_sql(DDL)
        insert(conn, "customers", customers)
        insert(conn, "addresses", addresses)
        insert(conn, "loyalty_accounts", loyalty)
        insert(conn, "support_tickets", tickets)
        insert(conn, "marketing_campaigns", campaigns)
        insert(conn, "campaign_responses", responses)
        # Re-grant the agents' read-only role (dropping the schema removed its privileges).
        conn.exec_driver_sql("""
            DO $$ BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_ro') THEN
                GRANT USAGE ON SCHEMA crm TO agent_ro;
                GRANT SELECT ON ALL TABLES IN SCHEMA crm TO agent_ro;
              END IF;
            END $$;""")
        for t in ["customers", "addresses", "loyalty_accounts", "support_tickets",
                  "marketing_campaigns", "campaign_responses"]:
            n = conn.execute(text(f"SELECT COUNT(*) FROM crm.{t}")).scalar()
            print(f"  postgres crm.{t:<20} {n:>6}")


if __name__ == "__main__":
    main()
