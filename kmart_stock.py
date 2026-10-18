"""Live Kmart stock checker — shared by the Flask app and the cloud API.

Queries Kmart's public getProductAvailability GraphQL (Akamai-primed curl_cffi
session, GET only) for national Home Delivery stock and per-state Click & Collect.
"""
import json
import urllib.parse

# State → representative (capital city) postcode for Click & Collect lookups
STATE_POSTCODES = {
    "NSW": "2000", "VIC": "3000", "QLD": "4000", "SA": "5000",
    "WA":  "6000", "TAS": "7000", "NT":  "0800", "ACT": "2600",
}
_GQL = "https://api.kmart.com.au/gateway/graphql"
_session = None


def _prime():
    """Create a curl_cffi session impersonating Chrome and prime Akamai cookies."""
    from curl_cffi import requests as creq
    sess = creq.Session(impersonate="chrome")
    sess.get("https://www.kmart.com.au/", timeout=20)
    return sess


def query_availability(keycode, postcode):
    """Run getProductAvailability for one keycode + postcode. Returns availability dict."""
    global _session

    query = ("query getProductAvailability($input:ProductAvailabilityQueryInput!)"
             "{getProductAvailability(input:$input){availability{"
             "HOME_DELIVERY{keycode poolName stock{available}} "
             "CLICK_AND_COLLECT{stock{totalAvailable} locations{location{state postcode}}}}}}")
    variables = {"input": {
        "country": "AU",
        "fulfilmentMethods": ["HOME_DELIVERY", "CLICK_AND_COLLECT"],
        "products": [{
            # quantity caps the returned "available" figure, so request a huge
            # number to surface the true national stock level.
            "keycode": keycode, "quantity": 999999,
            "isClickAndCollectOnly": False, "isNationalInventory": True,
        }],
        "postcode": postcode,
    }}
    qs = urllib.parse.urlencode({
        "operationName": "getProductAvailability",
        "query": query,
        "variables": json.dumps(variables),
    })
    url = f"{_GQL}?{qs}"
    # Apollo CSRF prevention: refused with HTTP 400 without these.
    headers = {"Referer": "https://www.kmart.com.au/", "accept": "*/*",
               "apollo-require-preflight": "true",
               "x-apollo-operation-name": "getProductAvailability"}

    if _session is None:
        _session = _prime()
    resp = _session.get(url, headers=headers, timeout=25)
    # Re-prime once if Akamai blocked (cookies expired)
    if resp.status_code == 403:
        _session = _prime()
        resp = _session.get(url, headers=headers, timeout=25)

    if resp.status_code != 200:
        raise RuntimeError(f"Kmart returned HTTP {resp.status_code}")
    data = json.loads(resp.text)
    if "errors" in data:
        raise RuntimeError(data["errors"][0].get("message", "GraphQL error"))
    avail = data.get("data", {}).get("getProductAvailability", {}).get("availability")
    if avail is None:
        raise RuntimeError("No availability data — SKU may not exist")
    return avail


def check_stock(sku, region="National"):
    """National HD stock + per-state C&C totals for a keycode.
    Returns the same shape the Flask utilities endpoint always served."""
    base = query_availability(sku, "3000")  # National HD pool is postcode-independent

    hd_list = base.get("HOME_DELIVERY") or []
    hd = hd_list[0] if hd_list else {}
    home_delivery = hd.get("stock", {}).get("available", 0)
    pool = hd.get("poolName")

    states_to_check = (
        list(STATE_POSTCODES.items())
        if region == "National"
        else [(region, STATE_POSTCODES.get(region, "3000"))]
    )

    state_rows = []
    for st, pc in states_to_check:
        try:
            avail = query_availability(sku, pc)
            cnc_list = avail.get("CLICK_AND_COLLECT") or []
            cnc = cnc_list[0] if cnc_list else {}
            total = cnc.get("stock", {}).get("totalAvailable", 0)
            stores = len(cnc.get("locations") or [])
        except Exception:
            total, stores = None, None
        state_rows.append({"state": st, "postcode": pc, "cnc_total": total, "stores": stores})

    return {
        "ok":            True,
        "sku":           sku,
        "region":        region,
        "home_delivery": home_delivery,
        "pool":          pool,
        "states":        state_rows,
    }
