"""Cloud research endpoint — eBay sold comps via ebay_api.scrape_sold (mocked)."""
import os

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

from fastapi.testclient import TestClient

import ebay_api
from cloud.main import app

H = {"X-API-Key": "dev-key"}
client = TestClient(app)

_ITEMS = [
    {"title": "Booster A", "price": 100.0, "currency": "AUD", "condition": "New", "sold_date": "1 Jul 2026", "url": None, "image": None},
    {"title": "Booster B", "price": 120.0, "currency": "AUD", "condition": "Used", "sold_date": "2 Jul 2026", "url": None, "image": None},
    {"title": "Booster C", "price": 80.0, "currency": "AUD", "condition": "New", "sold_date": "3 Jul 2026", "url": None, "image": None},
]


def test_sold_returns_items_and_summary(monkeypatch):
    monkeypatch.setattr(ebay_api, "scrape_sold", lambda q, m, l: _ITEMS)
    r = client.get("/research/sold?q=pokemon+booster", headers=H)
    assert r.status_code == 200
    d = r.json()
    assert len(d["items"]) == 3
    assert d["summary"]["count"] == 3
    assert d["summary"]["avg"] == 100.0
    assert d["summary"]["median"] == 100.0
    assert d["summary"]["min"] == 80.0 and d["summary"]["max"] == 120.0


def test_sold_excludes_outliers_from_stats(monkeypatch):
    items = [
        {"title": "Prismatic Evolutions ETB Sealed", "price": 240.0},
        {"title": "Prismatic Evolutions Elite Trainer Box", "price": 250.0},
        {"title": "Prismatic Evolutions ETB new", "price": 235.0},
        {"title": "Prismatic Evolutions ETB", "price": 260.0},
        {"title": "SEALED CASE of 6 Prismatic Evolutions Elite Trainer Boxes", "price": 1400.0},
        {"title": "Prismatic Evolutions single promo card", "price": 18.0},
    ]
    monkeypatch.setattr(ebay_api, "scrape_sold", lambda q, m, l: items)
    d = client.get("/research/sold?q=prismatic+etb", headers=H).json()
    assert d["summary"]["excluded"] == 2                 # case + loose card
    assert d["summary"]["count"] == 4
    assert 235 <= d["summary"]["avg"] <= 260             # not inflated by the $1400 case
    assert len(d["items"]) == 6                           # all still listed
    flagged = {round(it["price"]) for it in d["items"] if it["outlier"]}
    assert flagged == {1400, 18}


def test_sold_handles_scraper_error(monkeypatch):
    def boom(q, m, l):
        raise RuntimeError("eBay sold page unavailable")
    monkeypatch.setattr(ebay_api, "scrape_sold", boom)
    r = client.get("/research/sold?q=pokemon", headers=H)
    assert r.status_code == 502


def test_sold_requires_key():
    assert client.get("/research/sold?q=pokemon").status_code == 401


def test_sold_rejects_short_query():
    assert client.get("/research/sold?q=a", headers=H).status_code == 422
