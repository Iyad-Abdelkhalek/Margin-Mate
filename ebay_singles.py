"""Whether an eBay sale is a single card -- which the ledger does not track.

Only sealed product is stock here. A sold single (a Charizard, a PSA slab, a
"pick your card") came from no order the ledger knows about, so it would only
ever sit in the review queue. Singles are skipped as they sync.

The listing's own eBay category decides, because sellers' titles are not a
reliable signal: "CCG Individual Cards" or "Trading Card Singles" is a single;
any other category is not. Where eBay no longer returns the listing, a card
number ("125/165") or "Singles" in the title decides instead.

Some products are listed in a singles category but are sealed product the
business buys and resells: First Partner Illustration Collection sets, Topps
Winners Collections. Those are never singles, whatever eBay files them under;
config.json's ebay.not_singles adds to the list.
"""
import re
import urllib.parse

NOT_SINGLES = ("first partner", "winners collection")
SINGLE_CATEGORIES = ("CCG Individual Cards", "Trading Card Singles")
_CARD_NUMBER_RE = re.compile(r"\b\d{1,3}/\d{2,3}\b|\b[A-Z]{2,4}-\d{2,3}/\d{2,3}\b")
_SINGLES_WORD_RE = re.compile(r"\bSingles\b|\bPick Your Card\b", re.I)


def exceptions(cfg=None):
    extra = ((cfg or {}).get("ebay") or {}).get("not_singles") or []
    return tuple(NOT_SINGLES) + tuple(w.lower() for w in extra)


def is_single(title, category_path=None, cfg=None) -> bool:
    low = (title or "").lower()
    if any(k in low for k in exceptions(cfg)):
        return False
    if category_path:
        if any(c in category_path for c in SINGLE_CATEGORIES):
            return True
        if "Mixed Card Lots" in category_path:
            return bool(_CARD_NUMBER_RE.search(title or ""))
        return False
    return bool(_CARD_NUMBER_RE.search(title or "") or _SINGLES_WORD_RE.search(title or ""))


_token = {}


def _app_token(ebay):
    import time
    import ebay_api
    key = (ebay.get("client_id"), ebay.get("environment"))
    tok = _token.get(key)
    if tok and tok[1] > time.time() + 60:
        return tok[0]
    got = ebay_api.get_app_token(ebay["client_id"], ebay["client_secret"],
                                 ebay.get("environment", "production"))
    _token[key] = (got["access_token"], time.time() + int(got.get("expires_in", 7200)))
    return got["access_token"]


def category_of(db, listing_id, ebay):
    """The listing's eBay category path, remembered after the first lookup.
    "-" is a remembered miss (ended listings eBay no longer serves)."""
    if not listing_id:
        return None
    cached = db.get_cached_product("eBay category", str(listing_id))
    if cached:
        return None if cached == "-" else cached
    if not (ebay.get("client_id") and ebay.get("client_secret")):
        return None
    import ebay_api
    env = ebay.get("environment", "production")
    base = ebay_api._urls(env)["browse"].replace("/item_summary/search", "/item/get_item_by_legacy_id")
    try:
        data = ebay_api._browse_get(f"{base}?{urllib.parse.urlencode({'legacy_item_id': listing_id})}",
                                    _app_token(ebay), ebay.get("marketplace", "EBAY_AU"))
        path = data.get("categoryPath") or "-"
    except Exception:            # noqa: BLE001 -- an ended listing is a normal miss
        path = "-"
    db.cache_product("eBay category", str(listing_id), path)
    return None if path == "-" else path
