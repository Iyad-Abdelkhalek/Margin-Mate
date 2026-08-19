"""Kmart order-status tracker — polls the user's OWN Kmart account with their
own credentials via Playwright, and merges live order status into the same
orders table the email parsers write to.

Scope & ethics: this automates checking the user's own purchases through the
same pages they'd view manually — one account, low frequency, no bulk
scraping, no bypassing of protections.

Credentials come from KMART_EMAIL / KMART_PASSWORD env vars, falling back to
the gitignored config.json "kmart" block. Never hardcoded, never committed.

Layers:
- pure helpers (status normalisation, page parsing, DB merge, retry) — unit tested
- the Playwright driver (login/session/navigation) — selectors are PROVISIONAL
  until verified against a real order page supplied by the user; kept thin and
  isolated so that verification only touches _SELECTORS / fetch_order_status.
"""
import logging
import os
import re
import time

from bs4 import BeautifulSoup

import retailer_parsers as rp

logger = logging.getLogger("margin_mate.kmart_tracker")

BASE_URL = "https://www.kmart.com.au"
ORDERS_URL = f"{BASE_URL}/account/orders"
LOGIN_URL = f"{BASE_URL}/login"

# PROVISIONAL — to be verified against the user's real account pages.
_SELECTORS = {
    "login_email":    "input[type='email'], input[name='email'], #email",
    "login_password": "input[type='password'], input[name='password'], #password",
    "login_submit":   "button[type='submit']",
    "order_link":     "a[href*='/account/orders/']",
    "logged_in_hint": "[href*='/account'], [class*='account']",
}

_STATUS_RANK = {"confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4}


class KmartTrackerError(Exception):
    pass


# ── Pure helpers ─────────────────────────────────────────────────────────────

def normalise_status(raw: str):
    """Map Kmart's status wording onto the orders-table status vocabulary."""
    s = (raw or "").lower()
    if any(k in s for k in ("delivered",)):
        return "delivered"
    if any(k in s for k in ("dispatched", "shipped", "on its way", "on the way",
                            "out for delivery", "ready for collection")):
        return "shipped"
    if any(k in s for k in ("cancelled", "canceled", "refunded", "refund")):
        return "cancelled"
    if any(k in s for k in ("processing", "getting your order ready", "confirmed",
                            "order received", "preparing")):
        return "confirmed"
    return None


def _find_tracking(soup: BeautifulSoup):
    """Scan visible text + hrefs for a token matching a known carrier format."""
    candidates = []
    candidates += re.findall(r"\b[A-Za-z0-9]{8,25}\b", soup.get_text(" "))
    for a in soup.find_all("a", href=True):
        candidates += re.findall(r"[A-Za-z0-9]{8,25}", str(a["href"]))
    for token in candidates:
        carrier, url = rp._carrier_for(token)
        if carrier:
            return token, carrier, url
    return None, None, None


def parse_order_page(html: str) -> dict:
    """Extract status/tracking from an order-details page.

    PROVISIONAL parsing: status is looked up first in status-ish elements, then
    by keyword scan of the whole page. Once the user supplies a saved order
    page, this gets pinned to the real DOM with a fixture test."""
    soup = BeautifulSoup(html or "", "lxml")
    raw_status = None

    for el in soup.select("[class*='status' i], [data-status], [class*='Status']"):
        text = el.get_text(" ", strip=True)
        if text and normalise_status(text):
            raw_status = text
            break
    if not raw_status:
        page_text = soup.get_text(" ", strip=True)
        for phrase in ("out for delivery", "ready for collection", "on its way",
                       "delivered", "dispatched", "shipped", "cancelled", "refunded",
                       "getting your order ready", "processing"):
            m = re.search(re.escape(phrase), page_text, re.IGNORECASE)
            if m:
                raw_status = m.group(0)
                break

    status = normalise_status(raw_status) if raw_status else None
    tracking, carrier, tracking_url = _find_tracking(soup)
    return {
        "status": status,
        "raw_status": raw_status,
        "tracking_number": tracking,
        "carrier": carrier,
        "tracking_url": tracking_url,
        "needs_review": status is None,
    }


def get_open_kmart_orders(db) -> list:
    """Order numbers for Kmart orders that aren't delivered/cancelled yet."""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT DISTINCT order_number FROM orders "
        "WHERE merchant = 'Kmart' AND order_number IS NOT NULL "
        "AND status IN ('confirmed', 'shipped') ORDER BY order_number"
    ).fetchall()
    conn.close()
    return [r["order_number"] for r in rows]


def update_order_from_scrape(db, order_number: str, scrape: dict) -> list:
    """Merge a scrape result into the orders table. Returns human-readable
    change descriptions (empty when nothing new was learned)."""
    if not scrape.get("status"):
        return []

    conn = db.get_conn()
    existing = conn.execute(
        "SELECT * FROM orders WHERE merchant = 'Kmart' AND order_number = ? "
        "ORDER BY created_at DESC LIMIT 1", (order_number,)).fetchone()
    conn.close()

    changes = []
    if existing is None:
        changes.append(f"new order discovered: {order_number} ({scrape['status']})")
    else:
        if (_STATUS_RANK.get(scrape["status"], 0) > _STATUS_RANK.get(existing["status"], 0)):
            changes.append(f"status: {existing['status']} → {scrape['status']}")
        if scrape.get("tracking_number") and scrape["tracking_number"] != existing["tracking_number"]:
            changes.append(f"tracking: {scrape['tracking_number']} ({scrape.get('carrier') or 'unknown carrier'})")
        if scrape.get("estimated_delivery") and scrape["estimated_delivery"] != existing["estimated_delivery"]:
            changes.append(f"estimated delivery: {scrape['estimated_delivery']}")

    db.save_order_record({
        "merchant":            "Kmart",
        "order_number":        order_number,
        "status":              scrape["status"],
        "tracking_number":     scrape.get("tracking_number"),
        "carrier":             scrape.get("carrier"),
        "tracking_url":        scrape.get("tracking_url"),
        "estimated_delivery":  scrape.get("estimated_delivery"),
        "email_uid":           f"kmart-scrape:{order_number}:{scrape['status']}",
    }, [])

    if changes:
        logger.info("kmart order %s changed: %s", order_number, "; ".join(changes))
    return changes


def get_credentials(cfg: dict):
    email = os.environ.get("KMART_EMAIL") or (cfg.get("kmart") or {}).get("email")
    password = os.environ.get("KMART_PASSWORD") or (cfg.get("kmart") or {}).get("password")
    if not email or not password:
        raise KmartTrackerError(
            "Kmart credentials not set — set KMART_EMAIL/KMART_PASSWORD env vars "
            "or add them under \"kmart\" in config.json (kept local, never committed).")
    return email, password


def with_retries(fn, retries=3, base_delay=2.0):
    """Run fn with exponential backoff; re-raises the last error."""
    for attempt in range(retries):
        try:
            return fn()
        except Exception:
            if attempt == retries - 1:
                raise
            delay = base_delay * (2 ** attempt)
            logger.warning("kmart fetch attempt %d/%d failed; retrying in %.1fs",
                           attempt + 1, retries, delay, exc_info=True)
            time.sleep(delay)


# ── Playwright driver (selectors pending live verification) ──────────────────

def _profile_dir():
    import paths
    d = os.path.join(paths.get_data_dir(), "kmart_profile")
    os.makedirs(d, exist_ok=True)
    return d


def _ensure_logged_in(page, cfg):
    """If the account page bounced to a login form, sign in with the user's
    own credentials. The persistent profile keeps the session between runs."""
    if page.locator(_SELECTORS["login_password"]).count() == 0:
        return  # no login form visible — session still valid
    email, password = get_credentials(cfg)
    logger.info("kmart session expired — logging in")
    page.fill(_SELECTORS["login_email"], email)
    page.fill(_SELECTORS["login_password"], password)
    page.click(_SELECTORS["login_submit"])
    page.wait_for_load_state("networkidle", timeout=30000)
    if page.locator(_SELECTORS["login_password"]).count() > 0:
        raise KmartTrackerError("Kmart login failed — check credentials (or complete "
                                "any verification once in the visible browser).")


def fetch_order_status(order_number: str, cfg: dict, headless: bool = True) -> dict:
    """Open the user's order page and parse it. PROVISIONAL navigation — the
    order-detail URL/selector gets pinned once a sample order is provided."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(_profile_dir(), headless=headless)
        try:
            page = ctx.new_page()
            page.goto(ORDERS_URL, wait_until="networkidle", timeout=45000)
            _ensure_logged_in(page, cfg)
            if not page.url.startswith(ORDERS_URL):
                page.goto(ORDERS_URL, wait_until="networkidle", timeout=45000)

            # Find this order's detail link on the orders list
            link = page.locator(f"{_SELECTORS['order_link']}:has-text('{order_number}')")
            if link.count() == 0:
                link = page.locator(f"a:has-text('{order_number}')")
            if link.count() == 0:
                raise KmartTrackerError(f"Order {order_number} not found on the orders page")
            link.first.click()
            page.wait_for_load_state("networkidle", timeout=30000)
            return parse_order_page(page.content())
        finally:
            ctx.close()


def check_open_orders(cfg: dict, database) -> dict:
    """Poll every open Kmart order; merge results; report changes/errors."""
    get_credentials(cfg)  # fail fast with a clear message
    order_numbers = get_open_kmart_orders(database)
    result = {"checked": 0, "changed": [], "errors": []}
    for number in order_numbers:
        try:
            scrape = with_retries(lambda: fetch_order_status(number, cfg)) or {}
            result["checked"] += 1
            if scrape.get("needs_review"):
                result["errors"].append(f"{number}: page not recognised — parsing needs review")
                continue
            for change in update_order_from_scrape(database, number, scrape):
                result["changed"].append(f"{number}: {change}")
        except Exception as e:
            logger.error("kmart check failed for %s: %s", number, e)
            result["errors"].append(f"{number}: {e}")
    return result
