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


def _fetch_product_name(sku):
    """PROVISIONAL — fetch a product's title by keycode from Kmart's GraphQL.
    The exact query shape needs verification against a live keycode; isolated
    here so the cache path is testable and a live tweak touches only this fn."""
    import json as _json
    import urllib.parse
    global _session

    query = ("query getProducts($input:ProductableQueryInput!){"
             "getProducts(input:$input){products{keycode name}}}")
    variables = {"input": {"country": "AU", "keycodes": [str(sku)]}}
    qs = urllib.parse.urlencode({
        "operationName": "getProducts",
        "query": query,
        "variables": _json.dumps(variables),
    })
    url = f"{_GRAPHQL}?{qs}"
    headers = {"Referer": "https://www.kmart.com.au/", "accept": "*/*"}

    if _session is None:
        _session = _prime()
    resp = _session.get(url, headers=headers, timeout=25)
    if resp.status_code == 403:                     # Akamai cookie expired — re-prime once
        _session = _prime()
        resp = _session.get(url, headers=headers, timeout=25)
    if resp.status_code != 200:
        raise RuntimeError(f"Kmart returned HTTP {resp.status_code}")
    data = _json.loads(resp.text)
    products = (data.get("data", {}).get("getProducts", {}) or {}).get("products") or []
    return products[0].get("name") if products else None
