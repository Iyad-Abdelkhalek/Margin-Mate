"""eBay Sell Fulfillment API integration (OAuth 2.0, Authorization Code flow)."""

import base64
import json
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
    },
    "production": {
        "auth":   "https://auth.ebay.com/oauth2/authorize",
        "token":  "https://api.ebay.com/identity/v1/oauth2/token",
        "orders": "https://api.ebay.com/sell/fulfillment/v1/order",
        "browse": "https://api.ebay.com/buy/browse/v1/item_summary/search",
        "insights": "https://api.ebay.com/buy/marketplace_insights/v1_beta/item_sales/search",
    },
}

# Listing (Phase: eBay listing) needs inventory + account on top of order sync.
# NOTE: refresh tokens are scope-bound — after this change the user must
# re-connect eBay once to grant the new scopes.
_SCOPE = " ".join([
    "https://api.ebay.com/oauth/api_scope/sell.fulfillment.readonly",
    "https://api.ebay.com/oauth/api_scope/sell.inventory",
    "https://api.ebay.com/oauth/api_scope/sell.account.readonly",
])
_APP_SCOPE = "https://api.ebay.com/oauth/api_scope"


def _urls(env):
    return _URLS.get(env, _URLS["sandbox"])


def _basic_auth(client_id, client_secret):
    return base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()


def _get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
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


def refresh_access_token(client_id, client_secret, refresh_tok, env="sandbox"):
    """Use a refresh token to get a new access token."""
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
            "scope":         _SCOPE,
        },
    )


# ── Order fetching ────────────────────────────────────────────────────────────

def get_orders(access_token, env="sandbox", days_back=30):
    """Fetch all orders from the last N days, handling pagination."""
    urls = _urls(env)
    since = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    all_orders = []
    limit  = 50
    offset = 0
    while True:
        qs = urllib.parse.urlencode({
            "filter": f"creationdate:[{since}..]",
            "limit":  limit,
            "offset": offset,
        })
        data = _get(
            f"{urls['orders']}?{qs}",
            {
                "Authorization":  f"Bearer {access_token}",
                "Content-Type":   "application/json",
            },
        )
        batch = data.get("orders", [])
        all_orders.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return all_orders


# ── Order mapping ─────────────────────────────────────────────────────────────

def map_order(ebay_order):
    """Map an eBay order dict to the Margin Mate orders schema."""
    # Status
    fulfill_status = ebay_order.get("orderFulfillmentStatus", "NOT_STARTED")
    cancel_state   = ebay_order.get("cancelStatus", {}).get("cancelState", "")

    if cancel_state in ("CANCEL_REQUESTED", "COMPLETED"):
        status = "cancelled"
    elif fulfill_status == "FULFILLED":
        status = "delivered"
    elif fulfill_status == "IN_PROGRESS":
        status = "shipped"
    else:
        status = "confirmed"

    # Line items → description + qty
    line_items = ebay_order.get("lineItems", [])
    if len(line_items) == 1:
        description = line_items[0].get("title", "")
        qty = int(line_items[0].get("quantity", 1))
    elif line_items:
        titles = [li.get("title", "") for li in line_items[:3]]
        description = "; ".join(t for t in titles if t)
        if len(line_items) > 3:
            description += f" +{len(line_items) - 3} more"
        qty = sum(int(li.get("quantity", 1)) for li in line_items)
    else:
        description = ebay_order.get("orderId", "")
        qty = 1

    # Amount
    pricing = ebay_order.get("pricingSummary", {})
    total   = pricing.get("total", {})
    amount  = float(total.get("value", 0))

    # Tracking from first fulfillment instruction
    tracking_number = None
    carrier         = None
    for f in ebay_order.get("fulfillmentStartInstructions", []):
        step = f.get("shippingStep", {})
        if step.get("trackingNumber"):
            tracking_number = step["trackingNumber"]
            carrier = step.get("shippingCarrierCode")
            break

    order_date = ebay_order.get("creationDate", "")[:10]

    return {
        "merchant":        "eBay",
        "order_number":    ebay_order.get("orderId", ""),
        "status":          status,
        "item_description": description,
        "amount":          amount,
        "currency":        total.get("currency", "AUD"),
        "order_date":      order_date,
        "tracking_number": tracking_number,
        "carrier":         carrier,
        "email_uid":       f"ebay-{ebay_order.get('orderId', '')}",
        "quantity":        qty,
    }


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
