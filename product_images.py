"""Product thumbnails, taken from the retailer's own confirmation email.

The picture comes out of the order email rather than an image search: it's the
retailer's photo of the exact thing that was bought, so it can't be the wrong
variant, and it needs no API key or scraping.

URLs are remembered at parse time but nothing is fetched then — email ingestion
runs on a schedule and must not depend on the network being up or a CDN being
polite. The download happens the first time something actually wants to show
the image, and the result is cached as a small local file so it survives the
CDN rotating its paths months later.
"""
import hashlib
import io
import logging
import os
import re
import time

import paths

logger = logging.getLogger("margin_mate.product_images")

THUMB = (240, 240)
DIR_NAME = "product-images"
TIMEOUT = 15
MAX_BYTES = 8 * 1024 * 1024      # a product shot is tens of KB; this is a guard


def _dir() -> str:
    d = os.path.join(paths.get_data_dir(), DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def key_for(name: str) -> str:
    """A stable key for a product name.

    Case and punctuation vary between a retailer's email and what the user
    typed into inventory, so both land on the same thumbnail.
    """
    norm = re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20] if norm else ""


def remember(db, name, url, retailer=None, sku=None):
    """Record where a product's picture lives. Never downloads."""
    if not name or not url:
        return False
    k = key_for(name)
    if not k:
        return False
    conn = db.get_conn()
    try:
        # Don't overwrite a URL that already has a downloaded file behind it —
        # a working thumbnail beats a fresher link that might 404.
        row = conn.execute("SELECT file FROM product_images WHERE key = ?", (k,)).fetchone()
        if row and row["file"] and os.path.exists(os.path.join(_dir(), row["file"])):
            return False
        conn.execute("""
            INSERT INTO product_images (key, product_name, retailer, sku, source_url, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                source_url = excluded.source_url,
                retailer   = COALESCE(excluded.retailer, product_images.retailer),
                sku        = COALESCE(excluded.sku, product_images.sku),
                updated_at = excluded.updated_at
        """, (k, name, retailer, sku, url, time.strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
    finally:
        conn.close()
    return True


def _download(url) -> bytes | None:
    import requests
    try:
        r = requests.get(url, timeout=TIMEOUT, stream=True, headers={
            # Some CDNs serve a placeholder to unknown agents.
            "User-Agent": "Mozilla/5.0 (compatible; MarginMate/1.0)",
        })
        if not r.ok:
            logger.info("image %s -> HTTP %s", url[:80], r.status_code)
            return None
        data = r.raw.read(MAX_BYTES + 1, decode_content=True)
        if len(data) > MAX_BYTES:
            logger.info("image %s too large", url[:80])
            return None
        return data
    except Exception as e:                       # noqa: BLE001 - logged, not fatal
        logger.info("image %s failed: %s", url[:80], e)
        return None


def thumbnail(db, name) -> str | None:
    """Absolute path to this product's thumbnail, fetching it if needed.

    Returns None when there's no known URL or the fetch failed — the callers
    all treat a missing picture as normal, so a dead CDN degrades to no image
    rather than an error.
    """
    k = key_for(name)
    if not k:
        return None
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT source_url, file FROM product_images WHERE key = ?", (k,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None

    if row["file"]:
        path = os.path.join(_dir(), row["file"])
        if os.path.exists(path):
            return path

    if not row["source_url"]:
        return None
    data = _download(row["source_url"])
    if not data:
        return None

    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        img = img.convert("RGB")
        lanczos = getattr(Image, "Resampling", Image).LANCZOS
        img.thumbnail(THUMB, lanczos)
        fname = f"{k}.jpg"
        img.save(os.path.join(_dir(), fname), format="JPEG", quality=86, optimize=True)
    except Exception as e:                       # noqa: BLE001 - logged, not fatal
        logger.info("thumbnail for %r failed: %s", (name or "")[:60], e)
        return None

    conn = db.get_conn()
    try:
        conn.execute("UPDATE product_images SET file = ?, updated_at = ? WHERE key = ?",
                     (fname, time.strftime("%Y-%m-%d %H:%M:%S"), k))
        conn.commit()
    finally:
        conn.close()
    return os.path.join(_dir(), fname)


def has_image(db, name) -> bool:
    """Whether a picture is known — without fetching it."""
    k = key_for(name)
    if not k:
        return False
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM product_images WHERE key = ? AND (source_url IS NOT NULL "
            "OR file IS NOT NULL)", (k,)).fetchone()
    finally:
        conn.close()
    return row is not None
