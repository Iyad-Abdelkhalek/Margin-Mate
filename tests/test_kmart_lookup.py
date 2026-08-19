"""SKU → product-name cache + single-lookup resolution, and pipeline enrichment.

Design: on IMAP fetch, a Kmart item's SKU is resolved to its full product name
via a local cache. Cache hit → no Kmart request. Cache miss → exactly one Kmart
lookup, then cache it. Lookup failure falls back to the truncated email name."""
import email
import pathlib

import kmart_lookup as kl

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "emails"


def load(name):
    return email.message_from_bytes((FIXTURES / name).read_bytes())


# ── Cache ────────────────────────────────────────────────────────────────────

def test_product_cache_roundtrip(db):
    assert db.get_cached_product("Kmart", "43756032") is None
    db.cache_product("Kmart", "43756032", "Pokemon TCG: Mega Evolution — Chaos Booster Bundle")
    assert db.get_cached_product("Kmart", "43756032") == \
        "Pokemon TCG: Mega Evolution — Chaos Booster Bundle"


def test_cache_product_upsert_updates_name(db):
    db.cache_product("Kmart", "1", "Old name")
    db.cache_product("Kmart", "1", "New name")
    assert db.get_cached_product("Kmart", "1") == "New name"


# ── resolve_product_name ─────────────────────────────────────────────────────

def test_resolve_uses_cache_without_fetching(db):
    db.cache_product("Kmart", "43756032", "Full Cached Name")

    def fetch_must_not_run(sku):
        raise AssertionError("Kmart must not be hit when the SKU is cached")

    assert kl.resolve_product_name("43756032", db, fetcher=fetch_must_not_run) == "Full Cached Name"


def test_resolve_fetches_once_on_miss_then_caches(db):
    calls = []

    def fetch(sku):
        calls.append(sku)
        return "Fetched Full Name"

    assert kl.resolve_product_name("999", db, fetcher=fetch) == "Fetched Full Name"
    assert db.get_cached_product("Kmart", "999") == "Fetched Full Name"
    # Second resolution is served from cache — no second Kmart hit
    kl.resolve_product_name("999", db, fetcher=fetch)
    assert calls == ["999"]


def test_resolve_fetch_failure_returns_none_and_caches_nothing(db):
    def fetch(sku):
        raise RuntimeError("kmart down")

    assert kl.resolve_product_name("777", db, fetcher=fetch) is None
    assert db.get_cached_product("Kmart", "777") is None


# ── Pipeline enrichment ──────────────────────────────────────────────────────

def test_kmart_invoice_item_name_enriched_via_lookup(db, monkeypatch):
    import email_parser as ep
    import kmart_order
    monkeypatch.setattr(kmart_order, "enrich_from_email", lambda *a, **k: None)  # isolate the lookup path
    monkeypatch.setattr(kl, "resolve_product_name",
                        lambda sku, database, **kw: "Pokemon TCG: Mega Evolution — Chaos Booster Bundle (10pk)")
    checker = ep.EmailChecker({"merchants": {}})
    checker._process(load("kmart/invoice.eml"), "1", "Kmart", ep.PARSERS.get("kmart"))
    conn = db.get_conn()
    item = conn.execute("SELECT * FROM order_items ORDER BY id LIMIT 1").fetchone()
    conn.close()
    assert item["sku"] == "43756032"
    assert item["name"] == "Pokemon TCG: Mega Evolution — Chaos Booster Bundle (10pk)"


def test_kmart_enrichment_keeps_truncated_name_when_lookup_fails(db, monkeypatch):
    import email_parser as ep
    import kmart_order
    monkeypatch.setattr(kmart_order, "enrich_from_email", lambda *a, **k: None)  # isolate the lookup path
    monkeypatch.setattr(kl, "resolve_product_name", lambda sku, database, **kw: None)
    checker = ep.EmailChecker({"merchants": {}})
    checker._process(load("kmart/invoice.eml"), "2", "Kmart", ep.PARSERS.get("kmart"))
    conn = db.get_conn()
    item = conn.execute("SELECT * FROM order_items ORDER BY id LIMIT 1").fetchone()
    conn.close()
    assert item["name"].startswith("Pokemon Trading Card Game")   # email's truncated name
