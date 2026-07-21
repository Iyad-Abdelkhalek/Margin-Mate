"""EB Games (ebgames.com.au / EB World) account access — open preorders.

ebgames.com.au is a server-rendered ASP.NET site with a plain form login and no
bot wall, so a curl_cffi Chrome-impersonation session is enough — no browser.
Flow: GET /account/sign-in to collect cookies + the __RequestVerificationToken,
POST credentials to the same URL with PersistentLogin, then GET /order-history.

The signed-out /order-history page renders the sign-in form, which is our
session-validity signal: it must NEVER be parsed as "zero preorders".
"""
import logging
import re

logger = logging.getLogger("margin_mate.ebgames")

BASE = "https://www.ebgames.com.au"
SIGN_IN_URL = BASE + "/account/sign-in"
ORDER_HISTORY_URL = BASE + "/order-history"

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})")
_MONEY_RE = re.compile(r"\$\s*([\d,]+\.\d{2})")
_QTY_RE = re.compile(r"(\d+)")


class EbGamesError(Exception):
    """Base for user-displayable EB Games failures."""


class EbGamesAuthError(EbGamesError):
    """Login rejected, or the session is not valid."""


def _iso_date(text):
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    mo = _MONTHS.get(m.group(2).lower())
    if not mo:
        return None
    return f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"


def _money(text):
    m = _MONEY_RE.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _text(node, selector):
    el = node.select_one(selector)
    return el.get_text(" ", strip=True) if el else ""


def is_signed_out(html: str) -> bool:
    """True when the page served is the sign-in form rather than real content."""
    return 'action="/account/sign-in"' in (html or "") or "__RequestVerificationToken" in (html or "")


def parse_preorders(html: str) -> list:
    """Open preorders from an authenticated /order-history page.

    Raises EbGamesAuthError if handed a signed-out page — reporting an empty
    list there would look like the user's preorders had vanished.
    """
    from bs4 import BeautifulSoup

    if is_signed_out(html):
        raise EbGamesAuthError("Not signed in to EB Games (session expired)")

    soup = BeautifulSoup(html, "html.parser")
    out = []
    for order in soup.select(".order"):
        status = _text(order, ".order-status").lower()
        if "preorder" not in status and "pre-order" not in status:
            continue

        number = order.get("data-order-number") or None
        if not number:
            m = re.search(r"#\s*([A-Za-z0-9-]+)", _text(order, ".order-number"))
            number = m.group(1) if m else None

        line = order.select_one(".order-line")
        if line is None:
            continue

        qty_m = _QTY_RE.search(_text(line, ".qty"))
        out.append({
            "order_number": number,
            "supplier": "EB Games",
            "product_name": _text(line, ".product-name") or None,
            "quantity": int(qty_m.group(1)) if qty_m else 1,
            "unit_cost": _money(_text(line, ".unit-price")),
            "amount_paid": _money(_text(order, ".amount-paid")) or 0.0,
            "expected_date": _iso_date(_text(line, ".release-date")),
            "status": "pending",
        })
    return out
