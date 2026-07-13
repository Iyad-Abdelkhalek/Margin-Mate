"""Dev SKU-cache panel wiring — Settings card, controls, and JS controllers."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_settings_has_dev_cache_panel():
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert "Developer — SKU cache" in html
    assert 'id="dev-cache-list"' in html
    assert 'id="dev-cache-search"' in html
    assert "App.runKmartCatalogSync()" in html
    assert "App.addCachedProduct()" in html


def test_appjs_wires_dev_controllers():
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    for fn in ("async function loadProductCache", "async function addCachedProduct",
               "async function deleteCachedProduct", "async function runKmartCatalogSync"):
        assert fn in js, fn
    assert "loadProductCache, addCachedProduct, deleteCachedProduct, runKmartCatalogSync" in js
    assert "/api/dev/product-cache" in js and "/api/dev/kmart-catalog-sync" in js
    # loaded when Settings opens
    assert 'loadAnthropicSettings(); loadProductCache();' in js
