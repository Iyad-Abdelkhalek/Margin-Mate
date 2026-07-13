"""Server-side jobs — courier tracking + catalog sync against the cloud DB,
reusing the proven tracking_providers / kmart_catalog modules."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import tracking_providers as tp
from cloud import jobs
from cloud.db import Base
from cloud.models import Order, ProductCache


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}",
                           connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, future=True)()
    yield s
    s.close()


def test_poll_tracking_advances_delivered(session, monkeypatch):
    o = Order(merchant="Kmart", order_number="620121009", status="shipped",
              tracking_number="GPS00000001", carrier="GoPeople")
    session.add(o)
    session.commit()

    def fake_track(number, carrier_hint=None, verify=None):
        return tp.TrackingStatus(carrier="GoPeople", tracking_number=number, status="delivered",
                                 delivered=True, last_location="Exampleville",
                                 events=[tp.TrackingEvent("2026-07-13", "Delivered", "Exampleville")])

    monkeypatch.setattr(tp, "track", fake_track)
    rep = jobs.poll_tracking(session)
    assert rep["checked"] == 1
    assert any(d["order_number"] == "620121009" for d in rep["delivered"])
    session.refresh(o)
    assert o.status == "delivered"
    assert o.tracking.status == "delivered" and o.tracking.last_location == "Exampleville"
    assert o.tracking.events[0]["description"] == "Delivered"     # dataclass -> JSON


def test_poll_tracking_captures_errors(session, monkeypatch):
    o = Order(merchant="Target", order_number="T1", status="shipped",
              tracking_number="36X", carrier="Australia Post")
    session.add(o)
    session.commit()
    monkeypatch.setattr(tp, "track", lambda number, carrier_hint=None, verify=None:
                        tp.TrackingStatus(carrier="Australia Post", tracking_number=number, error="blocked"))
    rep = jobs.poll_tracking(session)
    assert any("blocked" in e["error"] for e in rep["errors"])
    session.refresh(o)
    assert o.status == "shipped"                                  # unchanged on error


def test_sync_catalog_writes_shared_cache(session):
    INDEX = "<loc>https://www.kmart.com.au/sitemap/au/product-sitemap-a.xml</loc>"
    SM = "<loc>https://www.kmart.com.au/product/pokemon-tcg-mega-evolution-booster-43756032/</loc>"

    def fetch(url):
        if "sitemap-index" in url:
            return INDEX
        if "product-sitemap-a" in url:
            return SM
        return ""

    rep = jobs.sync_catalog(session, config={}, fetch=fetch)
    assert rep["new"] == 1
    pc = session.get(ProductCache, {"retailer": "Kmart", "sku": "43756032"})
    assert pc.product_name.startswith("Pokemon")
