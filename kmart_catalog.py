"""Targeted Kmart catalog sync — harvest SKU → product-name for the reseller's
niche(s) from Kmart's public product **sitemap**, the sanctioned discovery
mechanism. Fetches the handful of sitemap files (not the catalog), keeps only
product URLs whose slug matches configured keywords (default: trading-card
niches), and caches SKU → name.

This is a light, TARGETED sync — a dozen file fetches on a daily schedule, never
a full-catalog crawl. Product URLs are /product/<slug>/<keycode>/, so the SKU
(keycode) and a readable name (slug) come straight from the URL — no per-product
request needed.
"""
import logging
import re

logger = logging.getLogger("margin_mate.kmart_catalog")

_SITEMAP_INDEX = "https://www.kmart.com.au/sitemap-index.xml"
_LOC_RE = re.compile(r"<loc>([^<]+)</loc>")
# Kmart product URLs are /product/<slug>-<keycode>/ — the keycode (SKU) is the
# trailing digit-run of the single slug segment.
_PRODUCT_RE = re.compile(r"/product/([a-zA-Z0-9\-]+)/")
_KEYCODE_RE = re.compile(r"^(.*)-(\d{6,})$")
_DEFAULT_KEYWORDS = [
    "pokemon", "trading-card", "tcg", "mega-evolution", "booster",
    "elite-trainer", "one-piece", "yu-gi-oh", "yugioh", "lorcana",
]


def _make_fetch(session=None):
    if session is not None:
        return lambda url: session.get(url, timeout=25).text
    from curl_cffi import requests as creq
    s = creq.Session(impersonate="chrome")
    try:
        s.get("https://www.kmart.com.au/", timeout=20)      # prime Akamai
    except Exception:
        pass
    return lambda url: s.get(url, headers={"Referer": "https://www.kmart.com.au/"}, timeout=30).text


def _name_from_slug(slug):
    words = slug.replace("-", " ").strip()
    return words.title() if words else None


def _config(config):
    if not isinstance(config, dict):
        return {}
    return (config.get("kmart") or {}).get("catalog_sync") or {}


def sync_categories(config, database, fetch=None):
    """Fetch the product sitemaps, cache SKU → name for URLs matching the niche
    keywords. Returns a report {sitemaps, scanned, matched, cached, new, errors}.
    Best-effort: a failed sitemap file is counted and skipped, not fatal."""
    cfg = _config(config)
    keywords = [k.lower() for k in (cfg.get("keywords") or _DEFAULT_KEYWORDS)]
    max_items = int(cfg.get("max_items", 8000))
    fetch = fetch or _make_fetch()

    report = {"sitemaps": 0, "scanned": 0, "matched": 0, "cached": 0, "new": 0, "errors": 0}
    try:
        index = fetch(_SITEMAP_INDEX) or ""
    except Exception as e:
        logger.warning("kmart catalog sync: sitemap index fetch failed: %s", e)
        report["errors"] += 1
        return report
    sitemaps = [u for u in _LOC_RE.findall(index) if "product-sitemap" in u]
    report["sitemaps"] = len(sitemaps)

    seen = set()
    for sm in sitemaps:
        try:
            xml = fetch(sm) or ""
        except Exception:
            report["errors"] += 1
            continue
        for m in _PRODUCT_RE.finditer(xml):
            km = _KEYCODE_RE.match(m.group(1))
            if not km:
                continue
            slug, sku = km.group(1), km.group(2)
            report["scanned"] += 1
            if sku in seen:
                continue
            low = slug.lower()
            if not any(k in low for k in keywords):
                continue
            seen.add(sku)
            report["matched"] += 1
            if report["cached"] >= max_items:
                continue
            name = _name_from_slug(slug)
            if not name:
                continue
            existing = database.get_cached_product("Kmart", sku)
            if existing == name:
                continue                                    # already current
            database.cache_product("Kmart", sku, name)
            report["cached"] += 1
            if existing is None:
                report["new"] += 1
    logger.info("kmart catalog sync: %s", report)
    return report
