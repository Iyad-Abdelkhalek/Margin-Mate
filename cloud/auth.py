"""Auth for the cloud API.

Two layers:
  require_api_key   — the master X-API-Key. Only the Next.js server holds it;
                      the browser never calls this API directly.
  current_user_id   — the acting user, from X-User-Id (set by the web server from
                      a verified Whop session). Data routers scope every query to
                      this id. None = unscoped (single-user/dev/admin tooling).

Because the browser can't reach this API without the master key, X-User-Id is
trusted: it always originates from the web server's session check, never the
client. Set MM_REQUIRE_USER=1 in production to reject calls that omit it.
"""
import os

from fastapi import Header, HTTPException

API_KEY = os.environ.get("MM_API_KEY", "dev-key")
REQUIRE_USER = os.environ.get("MM_REQUIRE_USER", "").lower() in ("1", "true", "yes")


def admin_whop_id():
    """The owner's Whop user id, read live from the env so it isn't frozen at
    import (matters for tests and for setting it post-deploy)."""
    return os.environ.get("MM_ADMIN_WHOP_USER_ID", "")


def require_api_key(x_api_key: str = Header(default=None)):
    if not API_KEY or x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")
    return True


def current_user_id(x_api_key: str = Header(default=None),
                    x_user_id: str = Header(default=None)):
    """Master key + the acting user id (or None). Data routers scope to it."""
    require_api_key(x_api_key)
    if x_user_id not in (None, ""):
        try:
            return int(x_user_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid X-User-Id")
    if REQUIRE_USER:
        raise HTTPException(status_code=401, detail="Missing X-User-Id")
    return None


def is_admin(db, uid):
    """True for the single-user/dev case (uid None) or the configured owner —
    the only identity allowed the global eBay connection and inbox ingestion."""
    if uid is None:
        return True
    admin = admin_whop_id()
    if not admin:
        return False
    from .models import User
    u = db.get(User, uid)
    return bool(u and u.whop_user_id and u.whop_user_id == admin)
