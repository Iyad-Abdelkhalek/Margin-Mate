"""Kmart SKU → full product name resolution, with a local cache.

Kmart's order emails truncate the product name but always carry the SKU
(keycode). This module resolves the full name:

  cache hit  → return it, no Kmart request
  cache miss → exactly ONE Kmart lookup, cache the result, return it
  failure    → None (caller keeps the email's truncated name)

The actual Kmart fetch (`_fetch_product_name`) is isolated behind the `fetcher`
seam so the cache logic is fully unit-tested; the live query itself is
PROVISIONAL until verified against Kmart (same curl_cffi Chrome-impersonation
session the stock checker already uses).
"""
import logging
import re

logger = logging.getLogger("margin_mate.kmart_lookup")

_GRAPHQL = "https://api.kmart.com.au/gateway/graphql"
_session = None


def resolve_product_name(sku, database, fetcher=None):
    """Full product name for a Kmart SKU. Cache-first; at most one live lookup
    on a miss. Returns None on lookup failure (caller keeps the truncated name)."""
    sku = str(sku)
    cached = database.get_cached_product("Kmart", sku)
    if cached:
        return cached
    fetcher = fetcher or _fetch_product_name
    try:
        name = fetcher(sku)
    except Exception as e:
        logger.warning("Kmart product lookup failed for SKU %s: %s", sku, e)
        return None
    if name:
        database.cache_product("Kmart", sku, name)
    return name


def enrich_items(items, database, fetcher=None):
    """Replace each item's truncated name with the resolved full name, in place.
    Best-effort — an item whose lookup fails keeps its email name."""
    for item in items:
        if not getattr(item, "sku", None):
            continue
        full = resolve_product_name(item.sku, database, fetcher=fetcher)
        if full:
            item.name = full
    return items


def _prime():
    """curl_cffi session impersonating Chrome + primed Akamai cookies."""
    from curl_cffi import requests as creq
    sess = creq.Session(impersonate="chrome")
    sess.get("https://www.kmart.com.au/", timeout=20)
    return sess


def _name_from_slug(url: str):
    """Kmart product URLs are /product/<slug>/<keycode>/ where the slug is the
    hyphenated product name — e.g. .../pokemon-tcg-mega-evolution-chaos-rising-
    booster-bundle/43756063/."""
    m = re.search(r"/product/([^/]+)/", url or "")
    if not m:
        return None
    # Kmart's current URLs end the slug with the keycode
    # (.../chaos-rising-booster-bundle-43756063/), which is not part of the name.
    slug = re.sub(r"-\d{6,}$", "", m.group(1))
    words = slug.replace("-", " ").strip()
    return words.title() if words else None


def _fetch_product_name(sku):
    """Fetch a product's name by keycode from Kmart's GraphQL gateway.

    Verified against the live API (2026-07-11): the query is `getProductsDetails`
    with input {product_ids, postcode}; the name is derived from data.url (the
    product-page slug). IMPORTANT: the details endpoint returns an empty array
    for out-of-stock / delisted products — which is the common reseller case
    (sold-out pre-orders) — so this returns None for those, and the caller keeps
    the truncated name from the email. The reliable full-name source for the
    user's OWN sold-out orders is the Kmart account order page (kmart_tracker)."""
    import json as _json
    import urllib.parse
    global _session

    query = ("query getProductsDetails($input:ProductDetailsInput!){"
             "getProductsDetails(input:$input){data{url}}}")
    variables = {"input": {"product_ids": [str(sku)], "postcode": "3000"}}
    qs = urllib.parse.urlencode({"query": query, "variables": _json.dumps(variables)})
    url = f"{_GRAPHQL}?{qs}"
    # Kmart's gateway is Apollo with CSRF prevention on: a GET without these
    # is refused with HTTP 400, which left every new Kmart order with the
    # email's truncated name. Same fix as kmart_order's order lookup.
    headers = {"Referer": "https://www.kmart.com.au/", "accept": "*/*",
               "apollo-require-preflight": "true",
               "x-apollo-operation-name": "getProductsDetails"}

    if _session is None:
        _session = _prime()
    resp = _session.get(url, headers=headers, timeout=25)
    if resp.status_code == 403:                     # Akamai cookie expired — re-prime once
        _session = _prime()
        resp = _session.get(url, headers=headers, timeout=25)
    if resp.status_code != 200:
        raise RuntimeError(f"Kmart returned HTTP {resp.status_code}")
    data = _json.loads(resp.text)
    rows = (data.get("data", {}) or {}).get("getProductsDetails") or []
    if not rows:
        return None                                 # out of stock / delisted — keep email name
    return _name_from_slug((rows[0].get("data") or {}).get("url") or "")
