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


# ── _name_from_slug ───────────────────────────────────────────────────────────
# Every test above injects a fake `fetcher`, which is the right seam for the
# cache logic but means _name_from_slug — the last step of the real fetch — had
# no coverage at all. It referenced `re` while the module only imported
# `logging`, so it raised NameError on every call. resolve_product_name catches
# broadly and returns None, so the failure surfaced as "lookup failed" and got
# read as Kmart having no data. The network round-trip was succeeding the whole
# time; the name was thrown away one line before it was returned.

def test_a_product_url_yields_the_name():
    assert kl._name_from_slug(
        "https://www.kmart.com.au/product/pokemon-tcg-30th-celebration-poster-collection/43818563/"
    ) == "Pokemon Tcg 30Th Celebration Poster Collection"


def test_a_url_with_no_product_path_yields_nothing():
    assert kl._name_from_slug("https://www.kmart.com.au/") is None
    assert kl._name_from_slug("") is None
    assert kl._name_from_slug(None) is None


def test_the_module_imports_what_the_slug_parser_uses():
    """The regression itself: a missing import that only fires at runtime."""
    assert hasattr(kl, "re"), (
        "kmart_lookup uses re.search in _name_from_slug; without the import "
        "every live lookup dies with NameError and is silently swallowed."
    )


# ── Kmart's gateway, as it answers in October 2026 ──────────────────────────

def test_the_keycode_at_the_end_of_a_slug_is_not_part_of_the_name():
    """Kmart's URLs now end the slug with the keycode; the name came back as
    '... Booster Bundle 43756063'."""
    import kmart_lookup
    url = "/product/pokemon-trading-card-game:-mega-evolution-chaos-rising-booster-bundle-43756063/"
    assert kmart_lookup._name_from_slug(url) == \
        "Pokemon Trading Card Game: Mega Evolution Chaos Rising Booster Bundle"
    # the older shape, keycode as its own path segment, still reads the same
    assert kmart_lookup._name_from_slug("/product/pokemon-tcg-booster-bundle/43756063/") == \
        "Pokemon Tcg Booster Bundle"


def test_the_name_lookup_sends_apollos_csrf_headers(monkeypatch):
    """Without them Kmart answers HTTP 400, and every new Kmart order kept the
    email's 50-character name."""
    import kmart_lookup
    seen = {}

    class Resp:
        status_code = 200
        text = '{"data":{"getProductsDetails":[{"data":{"url":"/product/a-b-c-43756063/"}}]}}'

    class Sess:
        def get(self, url, headers=None, timeout=None):
            seen.update(headers or {})
            return Resp()
    monkeypatch.setattr(kmart_lookup, "_session", Sess())
    assert kmart_lookup._fetch_product_name("43756063") == "A B C"
    assert seen["apollo-require-preflight"] == "true"
    assert seen["x-apollo-operation-name"] == "getProductsDetails"


def test_the_stock_check_sends_apollos_csrf_headers(monkeypatch):
    import kmart_stock
    seen = {}

    class Resp:
        status_code = 200
        text = '{"data":{"getProductAvailability":{"availability":{"HOME_DELIVERY":[]}}}}'

        def json(self):
            import json
            return json.loads(self.text)

    class Sess:
        def get(self, url, headers=None, timeout=None):
            seen.update(headers or {})
            return Resp()
    monkeypatch.setattr(kmart_stock, "_session", Sess())
    try:
        kmart_stock.query_availability("43756063", "3000")
    except Exception:
        pass                      # only the request is under test here
    assert seen["apollo-require-preflight"] == "true"
    assert seen["x-apollo-operation-name"] == "getProductAvailability"
