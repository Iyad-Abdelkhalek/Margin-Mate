"""Kmart order status + full product names via the tokenized order-tracking link.

Every Kmart order has a guest tracking link — kmart.com.au/track-my-order/details/?h=<hash>
— backed by an OPEN GraphQL endpoint. One authenticated-by-hash GET returns the order
status, the FULL (untruncated) item names, and tracking numbers, with no login and no
stored credentials. This replaces the Playwright-login approach for Phase 3.

Transport notes: the www front is Akamai-protected, so we prime a curl_cffi Chrome-
impersonation session first; the api.kmart.com.au gateway itself is open, but only over
**GET** (POST is Akamai-blocked). The hash is extracted from the Kmart email, where the
"track my order" link is wrapped in a SendGrid click-redirect that we unwrap.

Constraint: item names are only exposed once the order is *shipped* or *ready to collect*
— Kmart does not return line items for a still-processing order via this guest route, so
names for unshipped pre-orders resolve the moment the order ships (which is also when the
dispatch email arrives).
"""
import json
import logging
import re
import urllib.parse

logger = logging.getLogger("margin_mate.kmart_order")

_GRAPHQL = "https://api.kmart.com.au/gateway/graphql"
_ITEM = "items{itemNumber itemName itemQuantity itemPrice}"
_QUERY = (
    "query GetOrderForGuestByHash($hash: String!){getOrderByHash(hash: $hash){"
    "displayOrderId orderStatus orderDate orderType authorityToLeave "
    "shippedItems{trackingNumber carrier trackingLink " + _ITEM + "} "
    "collectedItems{" + _ITEM + "} readyToCollectItems{" + _ITEM + "}}}"
)
_HASH_RE = re.compile(r"[?&]h=([a-f0-9]{32,})")
_SENDGRID_RE = re.compile(r"https?://link\.orders\.kmart\.com\.au/ls/click\?[^\"'\s>]+")

# Kmart order status text → our tracking vocabulary.
_STATUS_MAP = {
    "fully shipped": "in_transit", "partially shipped": "in_transit", "shipped": "in_transit",
    "ready to collect": "ready_for_pickup", "collected": "delivered", "delivered": "delivered",
    "cancelled": "cancelled", "processing": "created", "order placed": "created",
    "order received": "created", "confirmed": "created",
}

_session = None


def _prime():
    """curl_cffi Chrome-impersonation session with primed Akamai cookies."""
    from curl_cffi import requests as creq
    s = creq.Session(impersonate="chrome")
    try:
        s.get("https://www.kmart.com.au/", timeout=20)
    except Exception:
        pass
    return s


def _sess(session):
    global _session
    if session is not None:
        return session
    if _session is None:
        _session = _prime()
    return _session


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def normalise_status(raw):
    return _STATUS_MAP.get((raw or "").strip().lower())


def _normalise(o):
    """Kmart OrderTrackingResponse → flat {order_number, status, items[], tracking[]}."""
    items, tracking, seen = [], [], set()
    for bucket in ("shippedItems", "collectedItems", "readyToCollectItems"):
        for grp in o.get(bucket) or []:
            tn = grp.get("trackingNumber")
            if tn:
                tracking.append({"tracking_number": tn, "carrier": grp.get("carrier"),
                                 "tracking_link": grp.get("trackingLink")})
            for it in grp.get("items") or []:
                sku = it.get("itemNumber")
                name = (it.get("itemName") or "").strip()
                if (sku, name) in seen:
                    continue
                seen.add((sku, name))
                items.append({"sku": sku, "name": name,
                              "quantity": _int(it.get("itemQuantity")),
                              "unit_price": _float(it.get("itemPrice"))})
    return {
        "order_number": o.get("displayOrderId"),
        "raw_status": o.get("orderStatus"),
        "status": normalise_status(o.get("orderStatus")),
        "order_date": (o.get("orderDate") or "")[:10] or None,
        "items": items,
        "tracking": tracking,
    }


def fetch_order_by_hash(hash, session=None):
    """One GET to the open gateway → normalized order dict, or None on failure.
    Never raises — a failure is logged and returns None (caller keeps what it has)."""
    if not hash:
        return None
    s = _sess(session)
    qs = urllib.parse.urlencode({"operationName": "GetOrderForGuestByHash",
                                 "variables": json.dumps({"hash": hash}), "query": _QUERY})
    try:
        # Kmart's gateway (Apollo) now refuses a GET without one of its
        # preflight headers as a possible CSRF -- HTTP 400 on every order.
        r = s.get(f"{_GRAPHQL}?{qs}",
                  headers={"Referer": "https://www.kmart.com.au/", "Accept": "application/json",
                           "apollo-require-preflight": "true",
                           "x-apollo-operation-name": "GetOrderForGuestByHash"},
                  timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        data = json.loads(r.text)
    except Exception as e:
        logger.warning("Kmart order fetch failed (hash %s…): %s", (hash or "")[:8], e)
        return None
    if data.get("errors"):
        logger.warning("Kmart order query errors: %s", data["errors"][:1])
        return None
    order = (data.get("data") or {}).get("getOrderByHash")
    return _normalise(order) if order else None


def extract_order_hash(html, session=None):
    """Find the order's ?h= hash in a Kmart email. Prefers a direct track-my-order
    link; otherwise follows the SendGrid click-wrappers until one lands on
    track-my-order. Returns the hash or None."""
    if not html:
        return None
    for m in _HASH_RE.finditer(html):
        if "track-my-order" in html[max(0, m.start() - 80):m.start()]:
            return m.group(1)
    links = [l.replace("&amp;", "&") for l in dict.fromkeys(_SENDGRID_RE.findall(html))]
    if not links:
        return None
    s = _sess(session)
    for l in links:
        try:
            r = s.get(l, timeout=20, allow_redirects=True)
            m = _HASH_RE.search(r.url or "")
            if m and "track-my-order" in (r.url or ""):
                return m.group(1)
        except Exception:
            continue
    return None


def enrich_from_email(items, html, database=None, session=None):
    """Resolve full product names for a Kmart order using the ?h= hash in the email.
    Maps full names onto `items` (objects with .sku/.name) by SKU, in place, and caches
    them. Best-effort: returns the fetched order dict (with status + tracking) or None;
    on any failure the truncated names are left untouched."""
    order = fetch_order_by_hash(extract_order_hash(html, session=session), session=session)
    if not order or not order.get("items"):
        return order
    by_sku = {str(it["sku"]): it for it in order["items"] if it.get("sku")}
    for item in items:
        sku = getattr(item, "sku", None)
        full = by_sku.get(str(sku)) if sku else None
        if full and full["name"]:
            item.name = full["name"]
            if database:
                try:
                    database.cache_product("Kmart", str(sku), full["name"])
                except Exception:
                    pass
    return order
