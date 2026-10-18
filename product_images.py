"""Product thumbnails: from the retailer's own confirmation email first, a web
search second.

The email's picture is the better one -- it's the retailer's photo of the exact
thing that was bought, so it can't be the wrong variant. Most retailers' emails
don't carry one we can use, though, so `find` falls back to a search the caller
supplies (the app searches eBay's live listings) and keeps only a result whose
title names the product.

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
    # curl_cffi, as every other fetch in the app uses: plain `requests` was
    # never a dependency, so on a fresh install every thumbnail raised
    # ModuleNotFoundError -- and because the import sat outside the try, that
    # was a server error on every inventory card rather than a missing picture.
    try:
        from curl_cffi import requests as creq
        # A browser's fingerprint: some CDNs serve a placeholder to unknown agents.
        r = creq.get(url, timeout=TIMEOUT, impersonate="chrome")
        if r.status_code >= 400:
            logger.info("image %s -> HTTP %s", url[:80], r.status_code)
            return None
        data = r.content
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


# ── when the email had no picture: a web search ──────────────────────────────

# Words every Pokemon product shares, so they say nothing about which one it is.
_STOP = {"pokemon", "pokémon", "tcg", "the", "and", "of", "a", "an", "trading", "card", "game"}
# Listings that show something other than one sealed product.
_NOT_IT = re.compile(r"\b(lots?|empty|code\s*cards?|sleeves?|proxy|custom|digital|online|repack|"
                     r"art\s*card|playmat|binder|toploaders?|case\s*only|box\s*only)\b"
                     r"|\b\d+\s*x\b|\bx\s*\d+\b", re.I)
SEARCH_AGAIN_DAYS = 7
# What kind of thing it is. Two different sets' Ultra-Premium Collections share
# all of these, so they can't be what tells one product from another.
_KIND = {"ultra", "premium", "collection", "elite", "trainer", "box", "booster", "bundle", "display",
         "tin", "mini", "blister", "pack", "packs", "etb", "upc", "sealed", "english", "new", "set",
         "case", "sticker", "poster", "figure", "special", "assorted", "styles", "random", "edition"}


def _words(text):
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP]


def rank_images(name, results):
    """Picture URLs from search results that are this product, best first.

    A result counts only if its title names at least 60% of the product's own
    words: a photo of the wrong product on a card people post is worse than no
    photo. Lots, multi-packs and accessories are passed over unless the product
    itself is one. eBay's small preview size is swapped for a sharper one.
    """
    want = set(_words(name))
    if not want:
        return []
    ours_is_odd = bool(_NOT_IT.search(name or ""))
    scored = []
    for r in results or []:
        img, title = r.get("image"), r.get("title") or ""
        if not img or (_NOT_IT.search(title) and not ours_is_odd):
            continue
        have = set(_words(title))
        cover = len(want & have) / len(want)
        # The words that say WHICH product -- the set, the series, the team --
        # must all be there. Numbers only when they're all there is ("151"):
        # sellers write a season as 2025/26, 25-26 or not at all.
        named = want - _KIND
        required = {w for w in named if not w.isdigit()} or named
        if cover < 0.6 or required - have:
            continue
        new = str(r.get("condition") or "").lower().startswith("new")
        scored.append((cover, new, -len(have - want), img))
    scored.sort(key=lambda t: t[:3], reverse=True)
    return [re.sub(r"/s-l\d+\.", "/s-l500.", t[3]) for t in scored]


def find(db, name, merchant=None, search=None):
    """This product's thumbnail path: the email's picture, else a web search's.

    `search(name)` returns candidate picture URLs, best first. A product the
    search found nothing for isn't searched again for SEARCH_AGAIN_DAYS. Never
    raises -- a missing picture is the normal case.
    """
    path = thumbnail(db, name)
    k = key_for(name)
    if path or search is None or not k:
        return path
    conn = db.get_conn()
    try:
        row = conn.execute("SELECT searched_at FROM product_images WHERE key = ?", (k,)).fetchone()
    finally:
        conn.close()
    now = time.time()
    if row and row["searched_at"]:
        try:
            when = time.mktime(time.strptime(row["searched_at"], "%Y-%m-%d %H:%M:%S"))
            if now - when < SEARCH_AGAIN_DAYS * 86400:
                return None
        except ValueError:
            pass
    try:
        urls = list(search(name) or [])
    except Exception as e:                      # noqa: BLE001 - logged, not fatal
        logger.info("image search for %r failed: %s", (name or "")[:60], e)
        urls = []
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for url in urls[:3]:
        conn = db.get_conn()
        try:
            conn.execute("""
                INSERT INTO product_images (key, product_name, retailer, source_url, source, updated_at)
                VALUES (?, ?, ?, ?, 'web', ?)
                ON CONFLICT(key) DO UPDATE SET source_url = excluded.source_url, source = 'web',
                    file = NULL, updated_at = excluded.updated_at
            """, (k, name, merchant, url, stamp))
            conn.commit()
        finally:
            conn.close()
        path = thumbnail(db, name)
        if path:
            break
    conn = db.get_conn()
    try:
        conn.execute("""
            INSERT INTO product_images (key, product_name, retailer, searched_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET searched_at = excluded.searched_at
        """, (k, name, merchant, stamp, stamp))
        conn.commit()
    finally:
        conn.close()
    return path
