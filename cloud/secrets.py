"""Encrypted server-side secret store.

Secrets (eBay OAuth bundle, future per-user credentials) are Fernet-encrypted
(AES-128-CBC + HMAC-SHA256, authenticated) before touching the database. The
encryption key is derived from MM_SECRET_KEY, which lives ONLY in the host's
environment — so a stolen database dump, backup, or SQL injection read yields
ciphertext, and a stolen key without the database yields nothing.

Rotate by setting MM_SECRET_KEY_OLD alongside a new MM_SECRET_KEY: reads try
the new key first, then the old; the next write re-encrypts under the new key.
"""
import base64
import hashlib
import json
import os

from cryptography.fernet import Fernet, InvalidToken

from .models import Setting


def _fernet(env_var="MM_SECRET_KEY"):
    raw = os.environ.get(env_var)
    if not raw:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def _require_fernet():
    f = _fernet()
    if f is None:
        raise RuntimeError("MM_SECRET_KEY is not set — required to store/read server secrets")
    return f


def set_secret(session, key: str, value: dict):
    token = _require_fernet().encrypt(json.dumps(value).encode()).decode()
    row = session.get(Setting, key)
    if row:
        row.value = token
    else:
        session.add(Setting(key=key, value=token))
    session.commit()


def get_secret(session, key: str):
    row = session.get(Setting, key)
    if not row or not row.value:
        return None
    f = _require_fernet()
    try:
        return json.loads(f.decrypt(row.value.encode()))
    except InvalidToken:
        old = _fernet("MM_SECRET_KEY_OLD")
        if old is not None:
            try:
                return json.loads(old.decrypt(row.value.encode()))
            except InvalidToken:
                pass
        raise RuntimeError(f"Secret '{key}' cannot be decrypted — wrong MM_SECRET_KEY?")
