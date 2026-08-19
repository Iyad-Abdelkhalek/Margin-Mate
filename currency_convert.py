"""Historical FX conversion for foreign-currency orders.

A NZ$264.99 order summed into AUD reports as 264.99 overstates it by ~22%, so a
foreign order is converted to the base currency using the rate **on the day it
was placed** — not today's rate, which would silently restate past orders every
time a report is opened.

Rates come from frankfurter.app (European Central Bank reference rates, free, no
API key). Historical rates never change, so every lookup is cached permanently
in the fx_rates table and the network is hit once per (date, pair).

Nothing here raises into ingestion: if the rate can't be fetched the order is
still imported with its original amount and currency, flagged as unconverted,
rather than being lost or silently mis-valued.
"""
import datetime
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("margin_mate.fx")

API = "https://api.frankfurter.app"
TIMEOUT = 15
# ECB publishes on business days only; a weekend order resolves to the prior
# rate, so allow the API to walk back rather than treating it as missing.
_MAX_LOOKBACK_DAYS = 7


def _fetch_rate(on_date: str, base: str, quote: str):
    """(rate, effective_date) from the ECB feed, or (None, None)."""
    url = f"{API}/{on_date}?{urllib.parse.urlencode({'base': base, 'symbols': quote})}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MarginMate/1.0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, ValueError, OSError) as e:
        logger.warning("fx lookup failed for %s %s->%s: %s", on_date, base, quote, e)
        return None, None
    rate = (data.get("rates") or {}).get(quote)
    if rate is None:
        logger.warning("fx response had no %s rate for %s", quote, on_date)
        return None, None
    # frankfurter reports which business day it actually used.
    return float(rate), data.get("date") or on_date


def get_rate(db, on_date, base: str, quote: str):
    """Rate to multiply `base` by to get `quote`, on `on_date`. None if unknown.

    Cached permanently — a historical ECB rate is immutable, so this is a
    one-time network call per (date, pair).
    """
    base, quote = (base or "").upper(), (quote or "").upper()
    if not base or not quote:
        return None
    if base == quote:
        return 1.0
    on_date = str(on_date)[:10]
    try:
        datetime.date.fromisoformat(on_date)
    except ValueError:
        return None

    cached = db.get_fx_rate(on_date, base, quote)
    if cached is not None:
        return cached

    rate, effective = _fetch_rate(on_date, base, quote)
    if rate is None:
        return None
    # Store under the requested date so a weekend order isn't re-fetched daily,
    # and under the effective date so the same business day is shared.
    db.save_fx_rate(on_date, base, quote, rate)
    if effective and effective != on_date:
        db.save_fx_rate(effective, base, quote, rate)
    return rate


# Cards and PayPal charge an international margin on top of the mid-market
# rate, so the ECB figure alone understates what actually leaves the account —
# on a real JB Hi-Fi NZ order the bank took A$227.60 where mid-market said
# A$218.08, a 4.36% gap. Configurable because it varies by card and provider.
DEFAULT_FX_MARGIN_PCT = 3.0


def margin_pct(cfg) -> float:
    try:
        return max(0.0, min(15.0, float(
            (cfg or {}).get("preferences", {}).get("fx_margin_pct", DEFAULT_FX_MARGIN_PCT))))
    except (TypeError, ValueError):
        return DEFAULT_FX_MARGIN_PCT


def convert_order(db, order: dict, base_currency: str = "AUD", cfg=None) -> dict:
    """Convert an order's amount into `base_currency` using the rate on its date.

    The stored amount is what the purchase really cost: the mid-market rate plus
    the card's international margin. The mid-market rate, the margin applied and
    the original foreign amount are all kept so the figure is auditable and can
    be corrected against a statement.

    Already-base orders pass through untouched. On lookup failure the original
    amount and currency are preserved and the order is left unconverted rather
    than mis-valued.
    """
    currency = (order.get("currency") or base_currency).upper()
    amount = order.get("amount")
    if amount is None or currency == base_currency.upper():
        return order

    on_date = order.get("order_date") or datetime.date.today().isoformat()
    rate = get_rate(db, on_date, currency, base_currency)
    if rate is None:
        logger.warning("order %s left in %s — no rate for %s",
                       order.get("order_number"), currency, on_date)
        return order

    pct = margin_pct(cfg)
    effective = rate * (1 + pct / 100.0)

    order = dict(order)
    order["original_amount"] = amount
    order["original_currency"] = currency
    order["fx_rate"] = round(effective, 6)      # the rate actually applied
    order["fx_mid_rate"] = rate                 # mid-market, for reference
    order["fx_margin_pct"] = pct
    order["amount"] = round(float(amount) * effective, 2)
    order["currency"] = base_currency.upper()
    return order
