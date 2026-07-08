"""eBay Sell API integration for creating and managing listings.

Official REST APIs only (no scraping):
- Inventory API  — inventory items, offers, publish/withdraw, locations
- Account API    — seller business policies (fulfillment/payment/return)
- Taxonomy API   — category suggestions (app token)
- Trading API    — UploadSiteHostedPictures, the supported way to host the
  user's own photos on eBay Picture Services (returns an EPS imageUrl)

All JSON HTTP goes through _request() so tests can mock the transport.
"""
import json
import re
import urllib.error
import urllib.request

_HOSTS = {
    "sandbox":    "https://api.sandbox.ebay.com",
    "production": "https://api.ebay.com",
}

# EBAY_AU category tree; other marketplaces can be added as needed
_CATEGORY_TREE_IDS = {"EBAY_AU": "15", "EBAY_US": "0", "EBAY_GB": "3", "EBAY_DE": "77"}
_TRADING_SITE_IDS = {"EBAY_AU": "15", "EBAY_US": "0", "EBAY_GB": "3", "EBAY_DE": "77"}

DEFAULT_LOCATION_KEY = "margin-mate-default"


class EbayListingError(Exception):
    """An eBay API error with the eBay error id preserved for handling/display."""

    def __init__(self, error_id, message):
        self.error_id = error_id
        super().__init__(f"eBay error {error_id}: {message}" if error_id else message)


def _urls(env):
    host = _HOSTS.get(env, _HOSTS["sandbox"])
    return {
        "inventory": f"{host}/sell/inventory/v1",
        "account":   f"{host}/sell/account/v1",
        "taxonomy":  f"{host}/commerce/taxonomy/v1",
        "trading":   f"{host}/ws/api.dll",
    }


def _request(method, url, token, body=None):
    """JSON request against the Sell/Taxonomy APIs. Raises EbayListingError on failure."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Content-Language": "en-AU",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            err = json.loads(raw)["errors"][0]
            raise EbayListingError(err.get("errorId"), err.get("longMessage") or err.get("message", raw))
        except (KeyError, ValueError, IndexError):
            raise EbayListingError(e.code, raw[:500])


# ── Payload mapping ──────────────────────────────────────────────────────────

def build_inventory_item(listing: dict) -> dict:
    """Map a Margin Mate listing row to an Inventory API inventory_item payload."""
    aspects = {
        k: [str(v)] for k, v in (listing.get("aspects") or {}).items()
        if v not in (None, "", [])
    }
    product = {"title": listing.get("title") or ""}
    if aspects:
        product["aspects"] = aspects
    if listing.get("image_urls"):
        product["imageUrls"] = listing["image_urls"]
    return {
        "product": product,
        "condition": listing.get("condition") or "NEW",
        "availability": {
            "shipToLocationAvailability": {"quantity": int(listing.get("quantity") or 1)}
        },
    }


def build_offer(listing: dict, merchant_location_key: str) -> dict:
    return {
        "sku":              listing["sku"],
        "marketplaceId":    listing.get("marketplace") or "EBAY_AU",
        "format":           "FIXED_PRICE",
        "availableQuantity": int(listing.get("quantity") or 1),
        "categoryId":       str(listing.get("category_id") or ""),
        "listingDescription": listing.get("description") or "",
        "merchantLocationKey": merchant_location_key,
        "pricingSummary": {
            "price": {"value": f"{float(listing.get('price') or 0):.2f}",
                      "currency": listing.get("currency") or "AUD"},
        },
        "listingPolicies": {
            "fulfillmentPolicyId": listing.get("fulfillment_policy_id"),
            "paymentPolicyId":     listing.get("payment_policy_id"),
            "returnPolicyId":      listing.get("return_policy_id"),
        },
    }


# ── Publish / end ────────────────────────────────────────────────────────────

def publish_listing(token, env, listing: dict, merchant_location_key: str) -> dict:
    """Upsert the inventory item, create/update the offer, publish it.
    Returns {"offer_id", "listing_id"}. Raises EbayListingError on any failure."""
    urls = _urls(env)
    sku = listing["sku"]

    _request("PUT", f"{urls['inventory']}/inventory_item/{sku}", token,
             build_inventory_item(listing))

    offer_payload = build_offer(listing, merchant_location_key)
    offer_id = listing.get("offer_id")
    if offer_id:
        _request("PUT", f"{urls['inventory']}/offer/{offer_id}", token, offer_payload)
    else:
        created = _request("POST", f"{urls['inventory']}/offer", token, offer_payload)
        offer_id = created.get("offerId")

    published = _request("POST", f"{urls['inventory']}/offer/{offer_id}/publish", token)
    return {"offer_id": offer_id, "listing_id": published.get("listingId")}


def end_listing(token, env, offer_id) -> None:
    _request("POST", f"{_urls(env)['inventory']}/offer/{offer_id}/withdraw", token)


# ── Inventory location ───────────────────────────────────────────────────────

def ensure_location(token, env, postcode, country="AU", key=DEFAULT_LOCATION_KEY) -> str:
    """Publishing needs a merchant location; create the default one if missing."""
    urls = _urls(env)
    try:
        _request("GET", f"{urls['inventory']}/location/{key}", token)
        return key
    except EbayListingError:
        pass
    _request("POST", f"{urls['inventory']}/location/{key}", token, {
        "location": {"address": {"postalCode": str(postcode), "country": country}},
        "name": "Margin Mate default",
        "merchantLocationStatus": "ENABLED",
        "locationTypes": ["WAREHOUSE"],
    })
    return key


# ── Policies & taxonomy ──────────────────────────────────────────────────────

def get_policies(token, env, marketplace="EBAY_AU") -> dict:
    urls = _urls(env)
    qs = f"?marketplace_id={marketplace}"
    fulfillment = _request("GET", f"{urls['account']}/fulfillment_policy{qs}", token)
    payment = _request("GET", f"{urls['account']}/payment_policy{qs}", token)
    returns = _request("GET", f"{urls['account']}/return_policy{qs}", token)
    return {
        "fulfillment": [{"id": p["fulfillmentPolicyId"], "name": p.get("name", "")}
                        for p in fulfillment.get("fulfillmentPolicies", [])],
        "payment":     [{"id": p["paymentPolicyId"], "name": p.get("name", "")}
                        for p in payment.get("paymentPolicies", [])],
        "return":      [{"id": p["returnPolicyId"], "name": p.get("name", "")}
                        for p in returns.get("returnPolicies", [])],
    }


def best_category(token, env, marketplace, query):
    """The single best category match for a product name, or None."""
    suggestions = suggest_categories(token, env, marketplace, query)
    return suggestions[0] if suggestions else None


def get_item_aspects(token, env, marketplace, category_id) -> list:
    """The item specifics (aspects) eBay expects for a category, so listings
    can be pre-filled with the right fields. Returns
    [{name, required, recommended, values}]."""
    tree = _CATEGORY_TREE_IDS.get(marketplace, "15")
    data = _request(
        "GET",
        f"{_urls(env)['taxonomy']}/category_tree/{tree}/get_item_aspects_for_category"
        f"?category_id={category_id}",
        token,
    )
    out = []
    for a in data.get("aspects", []):
        constraint = a.get("aspectConstraint", {})
        out.append({
            "name": a.get("localizedAspectName"),
            "required": bool(constraint.get("aspectRequired")),
            "recommended": constraint.get("aspectUsage") == "RECOMMENDED",
            "values": [v.get("localizedValue") for v in a.get("aspectValues", [])][:12],
        })
    return out


def suggest_categories(token, env, marketplace, query) -> list:
    tree = _CATEGORY_TREE_IDS.get(marketplace, "15")
    from urllib.parse import quote
    data = _request(
        "GET",
        f"{_urls(env)['taxonomy']}/category_tree/{tree}/get_category_suggestions?q={quote(query)}",
        token,
    )
    out = []
    for s in data.get("categorySuggestions", []):
        cat = s.get("category", {})
        ancestors = s.get("categoryTreeNodeAncestors", [])
        out.append({
            "id": cat.get("categoryId"),
            "name": cat.get("categoryName"),
            "path": " > ".join(a.get("categoryName", "") for a in reversed(ancestors)),
        })
    return out


# ── Picture upload (Trading API → eBay Picture Services) ────────────────────

def upload_picture(token, env, image_bytes: bytes, filename="image.jpg",
                   marketplace="EBAY_AU") -> str:
    """Host a user photo on eBay Picture Services; returns the EPS image URL."""
    from curl_cffi import requests as creq

    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<UploadSiteHostedPicturesRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
        "<PictureName>{}</PictureName>"
        "<PictureSet>Standard</PictureSet>"
        "</UploadSiteHostedPicturesRequest>"
    ).format(filename)

    resp = creq.post(
        _urls(env)["trading"],
        headers={
            "X-EBAY-API-COMPATIBILITY-LEVEL": "967",
            "X-EBAY-API-CALL-NAME": "UploadSiteHostedPictures",
            "X-EBAY-API-SITEID": _TRADING_SITE_IDS.get(marketplace, "15"),
            "X-EBAY-API-IAF-TOKEN": token,
        },
        files={
            "XML Payload": (None, xml, "text/xml"),
            "file": (filename, image_bytes, "application/octet-stream"),
        },
        timeout=60,
    )
    text = resp.text
    if resp.status_code != 200:
        raise EbayListingError(resp.status_code, text[:500])
    ack = re.search(r"<Ack>(\w+)</Ack>", text)
    if ack and ack.group(1) not in ("Success", "Warning"):
        err = re.search(r"<LongMessage>(.*?)</LongMessage>", text, re.DOTALL)
        code = re.search(r"<ErrorCode>(\d+)</ErrorCode>", text)
        raise EbayListingError(int(code.group(1)) if code else None,
                               err.group(1) if err else text[:500])
    m = re.search(r"<FullURL>(.*?)</FullURL>", text)
    if not m:
        raise EbayListingError(None, f"No image URL in eBay response: {text[:300]}")
    return m.group(1).replace("&amp;", "&")
