"""SQLite → cloud importer: full migration of orders/items/tracking/cache + idempotency."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cloud.db import Base
from cloud.importer import import_from_sqlite
from cloud.models import Order, ProductCache


def _make_flask_db(path):
    c = sqlite3.connect(path)
    c.executescript("""
      CREATE TABLE orders (id INTEGER PRIMARY KEY, merchant TEXT, order_number TEXT, status TEXT,
        item_description TEXT, amount REAL, currency TEXT, order_date TEXT, shipped_date TEXT,
        tracking_number TEXT, tracking_url TEXT, carrier TEXT, delivery_method TEXT,
        estimated_delivery TEXT, pickup_location TEXT, quantity INTEGER);
      CREATE TABLE order_items (id INTEGER PRIMARY KEY, order_id INTEGER, name TEXT, sku TEXT,
        quantity INTEGER, unit_price REAL);
      CREATE TABLE tracking_snapshots (order_id INTEGER PRIMARY KEY, tracking_number TEXT, carrier TEXT,
        status TEXT, last_location TEXT, estimated_delivery TEXT, events TEXT, checked_at TEXT);
      CREATE TABLE product_cache (retailer TEXT, sku TEXT, product_name TEXT, updated_at TEXT,
        PRIMARY KEY(retailer, sku));
    """)
    c.execute("INSERT INTO orders (id, merchant, order_number, status, amount, currency, tracking_number, carrier)"
              " VALUES (1,'Kmart','620121009','shipped',76.5,'AUD','GPS00000001','GoPeople')")
    c.execute("INSERT INTO order_items (order_id, name, sku, quantity, unit_price)"
              " VALUES (1,'Pokemon TCG Mega Evolution','43756032',10,7.65)")
    c.execute("INSERT INTO tracking_snapshots (order_id, tracking_number, carrier, status, events)"
              " VALUES (1,'GPS00000001','GoPeople','in_transit','[{\"d\":\"picked up\"}]')")
    c.execute("INSERT INTO product_cache (retailer, sku, product_name, updated_at)"
              " VALUES ('Kmart','43756032','Pokemon TCG Mega Evolution Chaos Rising Booster','2026-07-13')")
    c.commit()
    c.close()


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'cloud.db'}",
                           connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, future=True)()
    yield s
    s.close()


def test_import_migrates_everything(tmp_path, session):
    fpath = str(tmp_path / "orders.db")
    _make_flask_db(fpath)
    rep = import_from_sqlite(fpath, session)
    assert rep == {"orders": 1, "items": 1, "tracking": 1, "products": 1, "listings": 0,
                   "inventory": 0, "sales": 0, "expenses": 0, "preorders": 0, "batches": 0}

    o = session.query(Order).filter_by(order_number="620121009").first()
    assert o.merchant == "Kmart" and o.amount == 76.5
    assert o.items[0].sku == "43756032" and o.items[0].quantity == 10
    assert o.tracking.carrier == "GoPeople"
    assert o.tracking.events == [{"d": "picked up"}]          # JSON round-tripped
    pc = session.get(ProductCache, {"retailer": "Kmart", "sku": "43756032"})
    assert pc.product_name.startswith("Pokemon Trading") is False and "Mega Evolution" in pc.product_name


def test_import_is_idempotent(tmp_path, session):
    fpath = str(tmp_path / "orders.db")
    _make_flask_db(fpath)
    import_from_sqlite(fpath, session)
    rep2 = import_from_sqlite(fpath, session)
    assert rep2["orders"] == 0                                # matched + updated, not re-inserted
    assert session.query(Order).count() == 1                  # no duplicate order
    assert len(session.query(Order).first().items) == 1       # items replaced, not doubled
