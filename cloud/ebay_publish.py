"""Server-side eBay publishing — reuses ebay_listing.py with tokens from the
encrypted Setting store.

The OAuth bundle (client_id/secret, access/refresh tokens, environment,
marketplace, location_postcode) is seeded once from the EBAY_CONFIG env JSON and
thereafter lives Fernet-encrypted in the DB; refreshed tokens are re-encrypted
and persisted, mirroring the app's _ensure_ebay_token."""
import datetime
import json
import os

from .auth import is_admin
from .models import EbayListing
from .secrets import get_secret, set_secret

_LISTING_FIELDS = (
    "sku", "title", "description", "condition", "category_id", "price", "quantity",
    "currency", "marketplace", "image_urls", "aspects", "offer_id", "ebay_listing_id",
)


def _secret_key(uid):
    # Each user has their own encrypted eBay connection; the admin/dev keeps the
    # bare "ebay" key so the EBAY_CONFIG env seed still applies to the owner only.
    return "ebay" if uid is None else f"ebay:{uid}"


def _load_bundle(session, uid):
    key = _secret_key(uid)
    bundle = get_secret(session, key)
    # Only the owner/admin is seeded from the server's EBAY_CONFIG — a new
    # customer with no eBay connection gets a clean "not connected" error rather
    # than ever touching the owner's account.
    if bundle is None and is_admin(session, uid) and os.environ.get("EBAY_CONFIG"):
        bundle = json.loads(os.environ["EBAY_CONFIG"])
        set_secret(session, key, bundle)
    return bundle


def _user_ctx(session, uid):
    """(token, env, bundle) with a fresh access token, or raise."""
    import ebay_api
    import ebay_listing

    bundle = _load_bundle(session, uid)
    if not bundle or not bundle.get("access_token"):
        raise ebay_listing.EbayListingError(
            None, "eBay not connected on the server — set EBAY_CONFIG (or seed the "
                  "'ebay' secret) with client_id/client_secret/access_token/refresh_token")

    expiry = bundle.get("token_expiry", "")
    if expiry:
        exp_dt = datetime.datetime.fromisoformat(expiry)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=datetime.timezone.utc)
        if exp_dt <= datetime.datetime.now(datetime.timezone.utc):
            tokens = ebay_api.refresh_access_token(
                bundle["client_id"], bundle["client_secret"],
                bundle["refresh_token"], bundle.get("environment", "sandbox"))
            bundle["access_token"] = tokens["access_token"]
            if "refresh_token" in tokens:
                bundle["refresh_token"] = tokens["refresh_token"]
            bundle["token_expiry"] = (
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(seconds=tokens.get("expires_in", 7200))
            ).isoformat()
            set_secret(session, _secret_key(uid), bundle)   # rotated tokens re-encrypted
    return bundle["access_token"], bundle.get("environment", "sandbox"), bundle


def publish(session, row: EbayListing, uid=None):
    """Publish a listing row to eBay; updates the row in place. Returns ids."""
    import ebay_listing

    token, env, bundle = _user_ctx(session, uid)
    listing = {k: getattr(row, k) for k in _LISTING_FIELDS}
    try:
        location = ebay_listing.ensure_location(
            token, env, bundle.get("location_postcode", "3000"))
        result = ebay_listing.publish_listing(token, env, listing, location)
    except ebay_listing.EbayListingError as e:
        row.status = "error"
        row.error = str(e)
        session.commit()
        raise
    row.offer_id = result["offer_id"]
    row.ebay_listing_id = result["listing_id"]
    row.status = "published"
    row.error = None
    session.commit()
    return result


def end(session, row: EbayListing, uid=None):
    """Withdraw a published listing; marks the row ended."""
    import ebay_listing

    if not row.offer_id:
        raise ebay_listing.EbayListingError(None, "Listing was never published")
    token, env, _ = _user_ctx(session, uid)
    ebay_listing.end_listing(token, env, row.offer_id)
    row.status = "ended"
    session.commit()
    return {"ended": True}
