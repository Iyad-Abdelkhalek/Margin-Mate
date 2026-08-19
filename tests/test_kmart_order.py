"""Kmart order-by-hash fetcher: normalisation, the GraphQL GET, hash extraction
from emails (incl. SendGrid unwrap), and full-name enrichment onto parsed items."""
import json
import pathlib
import types

import kmart_order

FIX = pathlib.Path(__file__).parent / "fixtures" / "kmart" / "order_by_hash_shipped.json"
HASH = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _fixture_text():
    return FIX.read_text(encoding="utf-8")


class FakeResp:
    def __init__(self, status=200, text="", url=""):
        self.status_code = status
        self.text = text
        self.url = url


class FakeSession:
    """Handles both call shapes: SendGrid unwrap (returns a redirected .url) and the
    GraphQL GET (returns the fixture JSON)."""
    def __init__(self, graphql_text=None, unwrap_to=None):
        self.graphql_text = graphql_text
        self.unwrap_to = unwrap_to
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        if "link.orders.kmart.com.au" in url:
            return FakeResp(url=self.unwrap_to or url)
        if "api.kmart.com.au/gateway/graphql" in url:
            return FakeResp(status=200, text=self.graphql_text or _fixture_text())
        return FakeResp(url=url)


class Item:
    def __init__(self, sku, name):
        self.sku = sku
        self.name = name


# ── Normalisation ────────────────────────────────────────────────────────────

def test_normalise_full_names_and_tracking():
    data = json.loads(_fixture_text())
    norm = kmart_order._normalise(data["data"]["getOrderByHash"])
    assert norm["order_number"] == "620121009"
    assert norm["status"] == "in_transit"          # "fully shipped"
    assert norm["tracking"][0]["tracking_number"] == "GPS00000001"
    it = norm["items"][0]
    assert it["sku"] == "43756032"
    assert it["name"].startswith("Pokemon Trading Card Game")   # FULL, untruncated
    assert it["quantity"] == 10


def test_status_mapping():
    assert kmart_order.normalise_status("Fully Shipped") == "in_transit"
    assert kmart_order.normalise_status("Ready to Collect") == "ready_for_pickup"
    assert kmart_order.normalise_status("Delivered") == "delivered"
    assert kmart_order.normalise_status("Processing") == "created"


# ── fetch_order_by_hash ──────────────────────────────────────────────────────

def test_fetch_order_by_hash_ok():
    sess = FakeSession()
    order = kmart_order.fetch_order_by_hash(HASH, session=sess)
    assert order["order_number"] == "620121009"
    assert order["items"][0]["name"].startswith("Pokemon")
    assert any("api.kmart.com.au/gateway/graphql" in c for c in sess.calls)


def test_fetch_handles_non_200():
    class Bad(FakeSession):
        def get(self, url, **kw):
            return FakeResp(status=403, text="<html>Access Denied</html>")
    assert kmart_order.fetch_order_by_hash(HASH, session=Bad()) is None


def test_fetch_none_for_empty_hash():
    assert kmart_order.fetch_order_by_hash(None) is None


# ── Hash extraction ──────────────────────────────────────────────────────────

def test_extract_direct_hash_link():
    html = f'<a href="https://www.kmart.com.au/track-my-order/details/?h={HASH}">Track</a>'
    assert kmart_order.extract_order_hash(html) == HASH


def test_extract_hash_via_sendgrid_unwrap():
    html = '<a href="https://link.orders.kmart.com.au/ls/click?upn=REDACTED">Track my order</a>'
    sess = FakeSession(unwrap_to=f"https://www.kmart.com.au/track-my-order/details/?h={HASH}")
    assert kmart_order.extract_order_hash(html, session=sess) == HASH


def test_extract_none_when_no_track_link():
    assert kmart_order.extract_order_hash("<p>no links here</p>") is None


# ── enrich_from_email ────────────────────────────────────────────────────────

def test_enrich_maps_full_names_by_sku():
    items = [Item("43756032", "Pokemon Trading Card Ga")]   # truncated email name
    html = f'<a href="https://www.kmart.com.au/track-my-order/details/?h={HASH}">Track</a>'
    order = kmart_order.enrich_from_email(items, html, session=FakeSession())
    assert items[0].name.startswith("Pokemon Trading Card Game")   # replaced with full
    assert order["order_number"] == "620121009"


def test_enrich_caches_names(monkeypatch):
    cached = {}
    db = types.SimpleNamespace(cache_product=lambda r, s, n: cached.__setitem__((r, s), n))
    items = [Item("43756032", "trunc")]
    html = f'<a href="https://www.kmart.com.au/track-my-order/details/?h={HASH}">Track</a>'
    kmart_order.enrich_from_email(items, html, database=db, session=FakeSession())
    assert cached[("Kmart", "43756032")].startswith("Pokemon")


def test_enrich_noop_without_hash():
    items = [Item("43756032", "trunc")]
    assert kmart_order.enrich_from_email(items, "<p>nothing</p>", session=FakeSession()) is None
    assert items[0].name == "trunc"                # untouched
