"""Shared-key AI listing descriptions.

On the website every user's "Generate description" runs against ONE server-side
Anthropic key (ANTHROPIC_API_KEY / MM_ANTHROPIC_KEY), so customers need no key of
their own. To keep that spend bounded, each user gets a per-day generation quota
(MM_AI_DAILY_LIMIT, default 25) tracked in the encrypted settings store.
"""
import datetime
import os

from .secrets import _fernet, get_secret, set_secret


def server_key():
    return os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")


def _quota_key(uid):
    return f"ai_usage:{uid if uid is not None else 'owner'}"


def check_and_bump_quota(session, uid) -> bool:
    """True if the user is under today's limit (and records one use); False if
    they've hit it. No secret store (dev) => never blocks."""
    if _fernet() is None:
        return True
    limit = int(os.environ.get("MM_AI_DAILY_LIMIT", "25"))
    today = datetime.date.today().isoformat()
    key = _quota_key(uid)
    try:
        rec = get_secret(session, key) or {}
    except Exception:
        rec = {}
    count = rec.get("count", 0) if rec.get("date") == today else 0
    if count >= limit:
        return False
    try:
        set_secret(session, key, {"date": today, "count": count + 1})
    except Exception:
        pass
    return True


def generate_for_listing(session, uid, row) -> str:
    """HTML description for an EbayListing row, using the shared key + the user's
    own photos (image_urls). Raises listing_ai.ListingAiError with a displayable
    message on any failure (no key, quota hit, model error)."""
    import listing_ai

    key = server_key()
    if not key:
        raise listing_ai.ListingAiError("AI descriptions aren't available right now — try again later.")
    if not check_and_bump_quota(session, uid):
        limit = int(os.environ.get("MM_AI_DAILY_LIMIT", "25"))
        raise listing_ai.ListingAiError(f"Daily AI limit reached ({limit}/day) — try again tomorrow.")

    product = {
        "title": row.title or "",
        "condition": row.condition or "",
        "price": row.price,
        "aspects": row.aspects or {},
    }
    images = list(row.image_urls or [])
    cfg = {"anthropic": {"api_key": key, "model": listing_ai.DEFAULT_MODEL}}
    return listing_ai.generate_description(product, images, cfg)
