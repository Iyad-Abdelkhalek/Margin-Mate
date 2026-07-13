"""Targeted Kmart catalog sitemap sync + the dev product-cache manager."""
import database
import kmart_catalog

INDEX = (
    "<sitemapindex>"
    "<sitemap><loc>https://www.kmart.com.au/sitemap/au/category-sitemap.xml</loc></sitemap>"
    "<sitemap><loc>https://www.kmart.com.au/sitemap/au/product-sitemap-a.xml</loc></sitemap>"
    "<sitemap><loc>https://www.kmart.com.au/sitemap/au/product-sitemap-b.xml</loc></sitemap>"
    "</sitemapindex>"
)
SM_A = (
    "<urlset>"
    "<url><loc>https://www.kmart.com.au/product/pokemon-tcg-mega-evolution-chaos-rising-booster-43756032/</loc></url>"
    "<url><loc>https://www.kmart.com.au/product/oikiture-led-double-bed-frame-110033692/</loc></url>"
    "<url><loc>https://www.kmart.com.au/product/one-piece-card-game-starter-deck-55500011/</loc></url>"
    "</urlset>"
)
SM_B = (
    "<urlset>"
    "<url><loc>https://www.kmart.com.au/product/pokemon-tcg-mega-evolution-chaos-rising-booster-43756032/</loc></url>"  # dup across files
    "<url><loc>https://www.kmart.com.au/product/kids-trampoline-110099999/</loc></url>"
    "</urlset>"
)


def fake_fetch(url):
    if "sitemap-index" in url:
        return INDEX
    if "product-sitemap-a" in url:
        return SM_A
    if "product-sitemap-b" in url:
        return SM_B
    return ""


# ── Catalog sync ─────────────────────────────────────────────────────────────

def test_sync_caches_only_niche_matches(db):
    report = kmart_catalog.sync_categories({}, db, fetch=fake_fetch)
    assert report["sitemaps"] == 2
    assert report["matched"] == 2          # pokemon + one-piece (bed frame/trampoline skipped)
    assert report["new"] == 2
    # names come from the URL slug
    assert db.get_cached_product("Kmart", "43756032").startswith("Pokemon Tcg Mega Evolution")
    assert db.get_cached_product("Kmart", "55500011").startswith("One Piece Card Game")
    # non-matching products are NOT cached
    assert db.get_cached_product("Kmart", "110033692") is None


def test_sync_dedups_across_sitemaps_and_skips_current(db):
    kmart_catalog.sync_categories({}, db, fetch=fake_fetch)
    again = kmart_catalog.sync_categories({}, db, fetch=fake_fetch)
    assert again["new"] == 0               # everything already cached
    assert again["cached"] == 0            # nothing re-written (names unchanged)


def test_custom_keywords(db):
    cfg = {"kmart": {"catalog_sync": {"keywords": ["trampoline"]}}}
    report = kmart_catalog.sync_categories(cfg, db, fetch=fake_fetch)
    assert report["matched"] == 1
    assert db.get_cached_product("Kmart", "110099999").startswith("Kids Trampoline")


def test_sync_survives_bad_sitemap(db):
    def flaky(url):
        if "product-sitemap-b" in url:
            raise RuntimeError("boom")
        return fake_fetch(url)
    report = kmart_catalog.sync_categories({}, db, fetch=flaky)
    assert report["errors"] == 1
    assert report["new"] >= 1              # sitemap-a still processed


# ── Dev product-cache manager (DB + routes) ──────────────────────────────────

def test_list_and_delete_cached_products(db):
    db.cache_product("Kmart", "111", "Alpha Booster Box")
    db.cache_product("Kmart", "222", "Beta Elite Trainer")
    listing = db.list_cached_products()
    assert listing["total"] == 2
    assert {i["sku"] for i in listing["items"]} == {"111", "222"}
    # search filter
    assert db.list_cached_products(search="Elite")["items"][0]["sku"] == "222"
    # delete
    assert db.delete_cached_product("Kmart", "111") is True
    assert db.get_cached_product("Kmart", "111") is None
    assert db.delete_cached_product("Kmart", "nope") is False


def test_dev_product_cache_routes(db):
    import app as app_module
    client = app_module.app.test_client()
    # add
    r = client.post("/api/dev/product-cache",
                    json={"retailer": "Kmart", "sku": "999", "product_name": "Test Bundle"})
    assert r.status_code == 200
    assert db.get_cached_product("Kmart", "999") == "Test Bundle"
    # validation
    assert client.post("/api/dev/product-cache", json={"sku": "1"}).status_code == 400
    # list
    assert any(i["sku"] == "999" for i in client.get("/api/dev/product-cache").get_json()["items"])
    # delete
    assert client.delete("/api/dev/product-cache/Kmart/999").get_json()["deleted"] is True
