"""Auth for the cloud API.

v1 is single-user: a static API key via the `X-API-Key` header (set MM_API_KEY in
the environment). The dependency is deliberately the only auth touch-point, so
swapping to Supabase Auth / JWT verification later is a one-file change.
"""
import os

from fastapi import Header, HTTPException

API_KEY = os.environ.get("MM_API_KEY", "dev-key")


def require_api_key(x_api_key: str = Header(default=None)):
    if not API_KEY or x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")
    return True
