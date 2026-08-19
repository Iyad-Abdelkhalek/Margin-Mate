"""Per-user account settings — the customer's own inbox, Kmart login, and a view
of their eBay connection + shared-AI availability.

Credentials are Fernet-encrypted per user in the settings table (keys `imap:<uid>`
/ `kmart:<uid>`); GET never returns a stored password, only whether one is set.
Reads/writes require MM_SECRET_KEY (the encryption key lives only in the host env),
so a database dump alone reveals nothing.
"""
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..auth import current_user_id, is_admin
from ..db import get_db
from ..secrets import _fernet, get_secret, set_secret

router = APIRouter(prefix="/settings", tags=["settings"])

MASK = "••••••••"


class EmailSettings(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    password: Optional[str] = None          # MASK => keep existing
    scan_days_back: Optional[int] = None


class KmartSettings(BaseModel):
    email: Optional[str] = None
    password: Optional[str] = None          # MASK => keep existing


class SettingsIn(BaseModel):
    email: Optional[EmailSettings] = None
    kmart: Optional[KmartSettings] = None


def _imap_key(uid):
    return "imap" if uid is None else f"imap:{uid}"


def _kmart_key(uid):
    return "kmart" if uid is None else f"kmart:{uid}"


def _read(db, key):
    """Decrypt a per-user secret; never raise up to the request (a wrong key or
    missing store just reads as 'nothing configured')."""
    if _fernet() is None:
        return None
    try:
        return get_secret(db, key)
    except Exception:
        return None


def _ebay_connected(db, uid) -> bool:
    from .. import ebay_publish
    try:
        bundle = _read(db, ebay_publish._secret_key(uid))
        if bundle and bundle.get("access_token"):
            return True
    except Exception:
        pass
    # The owner is seeded from EBAY_CONFIG on first publish.
    return bool(is_admin(db, uid) and os.environ.get("EBAY_CONFIG"))


@router.get("")
def get_settings(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id)):
    imap = _read(db, _imap_key(uid)) or {}
    kmart = _read(db, _kmart_key(uid)) or {}
    ai_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("MM_ANTHROPIC_KEY")
    return {
        "email": {
            "configured": bool(imap.get("username")),
            "host": imap.get("host", "imap.gmail.com"),
            "port": int(imap.get("port", 993)),
            "username": imap.get("username", ""),
            "scan_days_back": int(imap.get("scan_days_back", 30)),
            "has_password": bool(imap.get("password")),
        },
        "kmart": {
            "configured": bool(kmart.get("email")),
            "email": kmart.get("email", ""),
            "has_password": bool(kmart.get("password")),
        },
        "ebay": {
            "connected": _ebay_connected(db, uid),
            "marketplace": "EBAY_AU",
        },
        "ai": {
            "mode": "shared",
            "available": bool(ai_key),
            "daily_limit": int(os.environ.get("MM_AI_DAILY_LIMIT", "25")),
        },
        "secret_store": _fernet() is not None,
    }


@router.put("")
def update_settings(payload: SettingsIn, db: Session = Depends(get_db),
                    uid: Optional[int] = Depends(current_user_id)):
    if _fernet() is None:
        raise HTTPException(503, "Secret storage isn't configured on the server (MM_SECRET_KEY).")

    if payload.email is not None:
        e = payload.email
        cur = _read(db, _imap_key(uid)) or {}
        pw = cur.get("password", "")
        if e.password not in (None, "", MASK):
            pw = e.password
        set_secret(db, _imap_key(uid), {
            "host": (e.host or cur.get("host") or "imap.gmail.com").strip(),
            "port": int(e.port or cur.get("port") or 993),
            "username": (e.username if e.username is not None else cur.get("username", "")).strip(),
            "password": pw,
            "scan_days_back": max(1, min(365, int(e.scan_days_back or cur.get("scan_days_back") or 30))),
        })

    if payload.kmart is not None:
        k = payload.kmart
        cur = _read(db, _kmart_key(uid)) or {}
        pw = cur.get("password", "")
        if k.password not in (None, "", MASK):
            pw = k.password
        set_secret(db, _kmart_key(uid), {
            "email": (k.email if k.email is not None else cur.get("email", "")).strip(),
            "password": pw,
        })

    return get_settings(db, uid)


@router.delete("/email")
def disconnect_email(db: Session = Depends(get_db), uid: Optional[int] = Depends(current_user_id)):
    """Forget the stored inbox credentials for this user."""
    if _fernet() is None:
        raise HTTPException(503, "Secret storage isn't configured on the server (MM_SECRET_KEY).")
    set_secret(db, _imap_key(uid), {})
    return {"disconnected": True}
