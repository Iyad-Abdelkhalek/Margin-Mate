"""eBay Sell Fulfillment API integration (OAuth 2.0, Authorization Code flow)."""

import base64
import json
import time
import re
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta, timezone

# ── Endpoints ────────────────────────────────────────────────────────────────

_URLS = {
    "sandbox": {
        "auth":   "https://auth.sandbox.ebay.com/oauth2/authorize",
        "token":  "https://api.sandbox.ebay.com/identity/v1/oauth2/token",
        "orders": "https://api.sandbox.ebay.com/sell/fulfillment/v1/order",
        "browse": "https://api.sandbox.ebay.com/buy/browse/v1/item_summary/search",
        "insights": "https://api.sandbox.ebay.com/buy/marketplace_insights/v1_beta/item_sales/search",
        "transactions": "https://apiz.sandbox.ebay.com/sell/finances/v1/transaction",
    },
    "production": {
        "auth":   "https://auth.ebay.com/oauth2/authorize",
        "token":  "https://api.ebay.com/identity/v1/oauth2/token",
        "orders": "https://api.ebay.com/sell/fulfillment/v1/order",
        "browse": "https://api.ebay.com/buy/browse/v1/item_summary/search",
        "insights": "https://api.ebay.com/buy/marketplace_insights/v1_beta/item_sales/search",
        "transactions": "https://apiz.ebay.com/sell/finances/v1/transaction",
    },
}

# Listing (Phase: eBay listing) needs inventory + account on top of order sync.
# NOTE: refresh tokens are scope-bound — after this change the user must
# re-connect eBay once to grant the new scopes.
BASE_SCOPE = " ".join([
    "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.inventory",
    "https://api.ebay.com/oauth/api_scope/sell.account.readonly",
])
# Postage bought through eBay is a charge in the seller's finances, not part of
# the order, so reading it needs its own scope.
FINANCES_SCOPE = "https://api.ebay.com/oauth/api_scope/sell.finances"
# What connecting asks for. A refresh must ask for no more than the user
# actually granted, or eBay refuses it and order sync stops along with it -- so
# refreshes use the scope saved at connect time (see has_scope), never this.
_SCOPE = f"{BASE_SCOPE} {FINANCES_SCOPE}"


def has_scope(granted, scope):
    """Whether a token granted `granted` (a space-separated string) covers `scope`."""
    return scope in (granted or "").split()
_APP_SCOPE = "https://api.ebay.com/oauth/api_scope"


def _urls(env):
    return _URLS.get(env, _URLS["sandbox"])


def _basic_auth(client_id, client_secret):
    return base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()


class EbayRateLimited(RuntimeError):
    """eBay asked us to slow down, or is briefly unavailable. Worth retrying."""


def _get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        # 429 and 5xx are transient; everything else is our problem to fix, not
        # something a retry will help with.
        if e.code == 429 or e.code >= 500:
            raise EbayRateLimited(f"eBay API {e.code}: {body}")
        raise RuntimeError(f"eBay API {e.code}: {body}")


def _post(url, headers, data):
    encoded = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"eBay token error {e.code}: {body}")


# ── OAuth helpers ─────────────────────────────────────────────────────────────

def get_auth_url(client_id, ru_name, env="sandbox"):
    """Return the URL to redirect the user to for eBay login."""
    urls = _urls(env)
    params = urllib.parse.urlencode({
        "client_id":     client_id,
        "response_type": "code",
        "redirect_uri":  ru_name,      # eBay uses the RuName here, not the actual URL
        "scope":         _SCOPE,
        "prompt":        "login",
    })
    return f"{urls['auth']}?{params}"


def exchange_code(client_id, client_secret, code, ru_name, env="sandbox"):
    """Exchange an authorization code for access + refresh tokens."""
    urls = _urls(env)
    return _post(
        urls["token"],
        {
            "Authorization":  f"Basic {_basic_auth(client_id, client_secret)}",
            "Content-Type":   "application/x-www-form-urlencoded",
        },
        {
            "grant_type":    "authorization_code",
            "code":          code,
            "redirect_uri":  ru_name,
        },
    )


def refresh_access_token(client_id, client_secret, refresh_tok, env="sandbox", scope=None):
    """Use a refresh token to get a new access token.

    `scope` is what the refresh token was granted. A token connected before
    postage was read from eBay was granted BASE_SCOPE, and asking it for more
    fails the refresh outright.
    """
    urls = _urls(env)
    return _post(
        urls["token"],
        {
            "Authorization":  f"Basic {_basic_auth(client_id, client_secret)}",
            "Content-Type":   "application/x-www-form-urlencoded",
        },
        {
            "grant_type":    "refresh_token",
            "refresh_token": refresh_tok,
            "scope":         scope or BASE_SCOPE,
        },
    )


# ── Order fetching ────────────────────────────────────────────────────────────

def get_order(access_token, env="sandbox", order_id=None):
    """One order by id, for re-applying a line the user has just mapped.

    review_items keeps only the line payload; the sale also needs the order's
    date, buyer and fulfilment state, so fetch the order rather than guess at
    them from what was stored.
    """
    urls = _urls(env)
    headers = {"Authorization": f"Bearer {access_token}",
               "Content-Type": "application/json"}
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return _get(f"{urls['orders']}/{order_id}", headers)
        except EbayRateLimited:
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            time.sleep(2 ** attempt)


def get_shipping_fulfillments(access_token, env="sandbox", order_id=None):
    """The shipments recorded against an order: each with its tracking number,
    carrier and when it was sent. Empty until the order has been posted."""
    urls = _urls(env)
    headers = {"Authorization": f"Bearer {access_token}",
               "Content-Type": "application/json"}
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return _get(f"{urls['orders']}/{order_id}/shipping_fulfillment",
                        headers).get("fulfillments", []) or []
        except EbayRateLimited:
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            time.sleep(2 ** attempt)


_MAX_ATTEMPTS = 5


def get_orders(access_token, env="sandbox", modified_since=None, days_back=30):
    """Sold orders modified since `modified_since` (ISO-8601 Z), paginated.

    Filters on lastmodifieddate, not creationdate: an order's fulfilment,
    cancellation or refund changes it long after it was created, and those
    transitions are exactly what sync exists to notice.

    Raises EbayRateLimited once backoff is exhausted. The caller must NOT
    advance its cursor on that -- the unread window would be skipped forever.
    """
    urls = _urls(env)
    if not modified_since:
        modified_since = (datetime.now(timezone.utc)
                          - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    all_orders, limit, offset = [], 50, 0
    headers = {"Authorization": f"Bearer {access_token}",
               "Content-Type": "application/json"}
    while True:
        qs = urllib.parse.urlencode({
            "filter": f"lastmodifieddate:[{modified_since}..]",
            "limit":  limit,
            "offset": offset,
        })
        for attempt in range(_MAX_ATTEMPTS):
            try:
                data = _get(f"{urls['orders']}?{qs}", headers)
                break
            except EbayRateLimited:
                if attempt == _MAX_ATTEMPTS - 1:
                    raise
                time.sleep(2 ** attempt)
        batch = data.get("orders", [])
        all_orders.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return all_orders


def get_transactions(access_token, env="sandbox", transaction_type="SHIPPING_LABEL",
                     since=None, until=None, marketplace="EBAY_AU"):
    """Money movements on the seller's eBay account (Finances API), paginated.

    A postage label bought through eBay is a SHIPPING_LABEL charge carrying the
    order it was bought for; voiding one comes back as a credit of the same
    type. `since`/`until` are datetimes. The range is read in 90-day slices so
    a long backfill never trips a limit on how wide one request may be.
    """
    urls = _urls(env)
    until = until or datetime.now(timezone.utc)
    since = since or until - timedelta(days=90)
    headers = {"Authorization": f"Bearer {access_token}",
               "Content-Type": "application/json",
               "X-EBAY-C-MARKETPLACE-ID": marketplace}
    stamp = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    out, start = [], since
    while start < until:
        end = min(start + timedelta(days=90), until)
        offset, limit = 0, 1000
        while True:
            qs = urllib.parse.urlencode({
                "filter": f"transactionType:{{{transaction_type}}},"
                          f"transactionDate:[{stamp(start)}..{stamp(end)}]",
                "limit": limit, "offset": offset,
            })
            for attempt in range(_MAX_ATTEMPTS):
                try:
                    data = _get(f"{urls['transactions']}?{qs}", headers)
                    break
                except EbayRateLimited:
                    if attempt == _MAX_ATTEMPTS - 1:
                        raise
                    time.sleep(2 ** attempt)
            batch = data.get("transactions", []) or []
            out.extend(batch)
            if len(batch) < limit:
                break
            offset += limit
        start = end
    return out


# ── Browse / Market Research API (application token) ───────────────────────────

def get_app_token(client_id, client_secret, env="sandbox"):
    """Client-credentials grant — returns the full token response dict."""
    urls = _urls(env)
    return _post(
        urls["token"],
        {
            "Authorization": f"Basic {_basic_auth(client_id, client_secret)}",
            "Content-Type":  "application/x-www-form-urlencoded",
        },
        {"grant_type": "client_credentials", "scope": _APP_SCOPE},
    )


def _browse_get(url, app_token, marketplace):
    req = urllib.request.Request(url, headers={
        "Authorization":             f"Bearer {app_token}",
        "X-EBAY-C-MARKETPLACE-ID":   marketplace,
        "Content-Type":              "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"{e.code}: {body[:300]}")


def search_active(app_token, query, env="sandbox", marketplace="EBAY_AU", limit=10):
    """Active listings via the Browse API item_summary/search."""
    urls = _urls(env)
    qs = urllib.parse.urlencode({"q": query, "limit": limit})
    data = _browse_get(f"{urls['browse']}?{qs}", app_token, marketplace)
    items = []
    for it in data.get("itemSummaries", []):
        price = it.get("price", {}) or {}
        seller = it.get("seller", {}) or {}
        items.append({
            "title":     it.get("title"),
            "price":     float(price.get("value", 0) or 0),
            "currency":  price.get("currency", "AUD"),
            "condition": it.get("condition") or "—",
            "feedback":  seller.get("feedbackScore"),
            "url":       it.get("itemWebUrl"),
            "image":     (it.get("image") or {}).get("imageUrl"),
        })
    return items


def listing_image(app_token, legacy_item_id, env="sandbox", marketplace="EBAY_AU"):
    """The listing's own photo, by its legacy (classic) item id, or None.

    getOrder returns no picture for a sold line, but every line carries its
    legacyItemId, and Browse can look a listing up by exactly that. The photo it
    returns is the one the seller uploaded — which is the point: a Pokemon set
    ships a dozen products whose titles differ by two words, and the seller's own
    photo is the only thing that tells them apart at a glance.
    """
    if not legacy_item_id:
        return None
    base = _urls(env)["browse"].replace("/item_summary/search", "/item/get_item_by_legacy_id")
    qs = urllib.parse.urlencode({"legacy_item_id": str(legacy_item_id)})
    try:
        data = _browse_get(f"{base}?{qs}", app_token, marketplace)
    except Exception:                       # noqa: BLE001 -- a missing picture is normal
        return None
    url = ((data.get("image") or {}).get("imageUrl")
           or next((i.get("imageUrl") for i in (data.get("additionalImages") or [])
                    if i.get("imageUrl")), None))
    return url or None


def search_sold(app_token, query, env="sandbox", marketplace="EBAY_AU", limit=10):
    """Sold/completed listings via the Marketplace Insights API (limited access)."""
    urls = _urls(env)
    qs = urllib.parse.urlencode({"q": query, "limit": limit})
    data = _browse_get(f"{urls['insights']}?{qs}", app_token, marketplace)
    items = []
    for it in data.get("itemSales", []):
        price = it.get("lastSoldPrice", {}) or it.get("price", {}) or {}
        items.append({
            "title":      it.get("title"),
            "price":      float(price.get("value", 0) or 0),
            "currency":   price.get("currency", "AUD"),
            "condition":  it.get("condition") or "—",
            "sold_date":  it.get("lastSoldDate"),
            "url":        it.get("itemWebUrl"),
        })
    return items


# ── Sold listings via public website scrape (fallback for Insights API) ────────
# eBay's Marketplace Insights API needs special approval, but the same sold data
# is public on the website (LH_Sold=1). We fetch it with a browser-impersonating
# session so it isn't blocked.

_EBAY_DOMAINS = {
    "EBAY_AU": "www.ebay.com.au", "EBAY_US": "www.ebay.com",
    "EBAY_GB": "www.ebay.co.uk",  "EBAY_DE": "www.ebay.de",
}
_ebay_scrape_session = None


def _ebay_scrape_prime(domain):
    from curl_cffi import requests as creq
    sess = creq.Session(impersonate="chrome")
    sess.get(f"https://{domain}/", timeout=20)
    return sess


# eBay periodically renames its result-card classes (2026: s-card/s-item →
# su-card-container/su-item-card). Selectors list new first, old as fallback.
_CARD_SELECTORS = ".su-card-container, .s-card, li.s-item"
_TITLE_SELECTORS = ".su-item-card__title, .s-card__title, .s-item__title"
_PRICE_SELECTORS = (".su-card-container__attributes__primary, [class*='price'], "
                    ".s-card__price, .s-item__price")


def _card_title(card):
    el = card.select_one(_TITLE_SELECTORS)
    return el.get_text(strip=True) if el else ""


def _has_real_cards(cards):
    return any(t and not t.lower().startswith("shop on ebay")
               for t in (_card_title(c) for c in cards))


def scrape_sold(query, marketplace="EBAY_AU", limit=10):
    import re as _re
    from bs4 import BeautifulSoup
    global _ebay_scrape_session

    domain = _EBAY_DOMAINS.get(marketplace, "www.ebay.com.au")
    qs = urllib.parse.urlencode({
        "_nkw": query, "LH_Sold": "1", "LH_Complete": "1", "_ipg": "60",
    })
    url = f"https://{domain}/sch/i.html?{qs}"
    headers = {"Referer": f"https://{domain}/", "Accept-Language": "en-AU,en;q=0.9"}

    def _fetch():
        return _ebay_scrape_session.get(url, headers=headers, timeout=25)

    if _ebay_scrape_session is None:
        _ebay_scrape_session = _ebay_scrape_prime(domain)

    # eBay intermittently returns the search page WITHOUT result cards — a 200 with
    # zero .s-card — to cold/untrusted sessions (~75% of the time). A warm session
    # that has already seen results keeps returning them reliably, so retry on the
    # SAME session until real cards appear; only re-prime on a hard 403 (a re-prime
    # resets the session's warmth, so we avoid it on empty-but-200 responses).
    soup, cards = None, []
    for _ in range(8):
        resp = _fetch()
        if resp.status_code == 403:
            _ebay_scrape_session = _ebay_scrape_prime(domain)
            continue
        if resp.status_code != 200:
            continue
        soup = BeautifulSoup(resp.text, "lxml")
        cards = soup.select(_CARD_SELECTORS)
        if _has_real_cards(cards):
            break
    if soup is None:
        raise RuntimeError("eBay sold page unavailable (no 200 response)")
    conditions = ("Brand new", "Brand New", "Pre-owned", "Pre-Owned",
                  "New (other)", "Opened", "Used", "New")
    items = []
    for c in cards:
        title = _card_title(c)
        if not title or title.lower().startswith("shop on ebay"):
            continue
        price_el = c.select_one(_PRICE_SELECTORS)
        price_txt = price_el.get_text(strip=True) if price_el else ""
        m = _re.search(r"[\d,]+\.\d{2}", price_txt) or _re.search(r"[\d,]+", price_txt)
        price = float(m.group().replace(",", "")) if m else 0

        block_txt = c.get_text(" ", strip=True)
        dm = _re.search(r"Sold\s+(\d{1,2}\s+\w{3,9}\s+\d{4})", block_txt)
        sold_date = dm.group(1) if dm else None
        cond = next((k for k in conditions if k.lower() in block_txt.lower()), "—")

        link = c.select_one("a[href*='/itm/']")
        img  = c.select_one("img")
        items.append({
            "title":     title,
            "price":     price,
            "currency":  "AUD" if marketplace == "EBAY_AU" else "",
            "condition": cond,
            "sold_date": sold_date,
            "url":       link.get("href") if link else None,
            "image":     (img.get("src") or img.get("data-src")) if img else None,
        })
        if len(items) >= limit:
            break
    return items


# Matches multi-pack / case listings that should be excluded from price stats.
# Deliberately conservative to avoid flagging single boxes (e.g. "Box (36 packs)"
# must NOT match, so bare "packs"/"Nx" are excluded).
_MULTIPACK_RE = re.compile(
    r"\bcases?\b"                       # case / cases / sealed case
    r"|\bcarton\b"
    r"|\blot\s+of\b"
    r"|\bbundle\s+of\b"
    r"|\bset\s+of\s+\d+\b"
    r"|\b([2-9]|\d{2,})\s*(?:x\s*)?(?:booster\s+)?boxes\b"   # "6 boxes", "2 booster boxes"
    r"|\bx\s*([2-9]|\d{2,})\s*(?:booster\s+)?boxes\b",       # "x6 boxes"
    re.IGNORECASE,
)


def _quantile(data, q):
    if len(data) == 1:
        return data[0]
    pos = (len(data) - 1) * q
    lo = int(pos)
    frac = pos - lo
    if lo + 1 < len(data):
        return data[lo] + (data[lo + 1] - data[lo]) * frac
    return data[lo]


def summarise_sold(rows):
    """Tag outliers and summarise on the remaining 'normal' prices.

    Two-stage filter so high-priced multi-packs (e.g. a case of 6 booster boxes)
    never inflate the average:
      1. Title keywords flag obvious multi-packs/cases — reliable even when they
         make up a large share of results (where IQR alone fails).
      2. A ratio-to-median band removes remaining outliers (single promo cards,
         loose cards, a half box, a case) from what's left.
    Flagged items still appear in the list (r["outlier"] = True), just excluded
    from the stats. Shared by the desktop app and the cloud API so both agree."""
    priced = [r for r in rows if r.get("price")]
    for r in rows:
        r["outlier"] = False
    if not priced:
        return {"count": 0, "avg": None, "min": None, "max": None, "median": None, "excluded": 0}

    # Stage 1 — keyword-based multipack/case detection
    for r in priced:
        if _MULTIPACK_RE.search(r.get("title", "")):
            r["outlier"] = True

    # Stage 2 — ratio-to-median band on the remaining prices.
    normal = [r for r in priced if not r["outlier"]]
    nprices = sorted(r["price"] for r in normal)
    if len(nprices) >= 4:
        med = _quantile(nprices, 0.5)
        if med > 0:
            lower, upper = med * 0.4, med * 2.5
            for r in normal:
                if r["price"] < lower or r["price"] > upper:
                    r["outlier"] = True

    kept = sorted(r["price"] for r in priced if not r["outlier"])
    if not kept:                       # everything flagged — fall back to all
        for r in priced:
            r["outlier"] = False
        kept = sorted(r["price"] for r in priced)

    return {
        "count":    len(kept),
        "avg":      round(sum(kept) / len(kept), 2),
        "min":      round(kept[0], 2),
        "max":      round(kept[-1], 2),
        "median":   round(_quantile(kept, 0.5), 2),
        "excluded": len(priced) - len(kept),
    }
