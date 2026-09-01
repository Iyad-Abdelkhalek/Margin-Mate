"""eBay AU selling fees — the fallback used when an order reports none.

Mirrors the engine in static/js/app.js, which stays authoritative for the sale
modal: that runs on every keystroke, and routing it through the server would
cost a round trip per character. tests/test_ebay_fees.py pins the constants in
both files so the two cannot drift apart silently — which is exactly how the
Sales-card bug happened, where one surface omitted fees that every other figure
subtracted.

The ad rate is GST-EXCLUSIVE: promoted listings carry 10% on top, while the
final value fee is already GST-inclusive. Missing that understates every
promoted sale, which a real eBay invoice caught once already.
"""

FIXED_FEE = 0.30    # per order
BAND      = 4000    # band boundary, AUD
RATE_LOW  = 0.134   # to the band
RATE_HIGH = 0.025   # above it
AD_GST    = 0.10    # added to the ad rate only


def calculate(sale_price, shipping=0.0, ad_rate=0.0, fvf_discount=0.0):
    """Total selling fee for one sale, in AUD.

    `sale_price` and `shipping` are what the BUYER paid — eBay charges its cut
    on the postage they were charged, not on what posting it cost you.
    `ad_rate` is a fraction (0.03 for 3%). `fvf_discount` discounts the final
    value fee only, as an eBay promo does, and is clamped so a stray value
    cannot invert or over-credit the fee.
    """
    total = float(sale_price or 0) + float(shipping or 0)
    if total <= 0:
        return 0.0

    if total <= BAND:
        fvf = total * RATE_LOW
    else:
        fvf = BAND * RATE_LOW + (total - BAND) * RATE_HIGH

    discount = min(1.0, max(0.0, float(fvf_discount or 0)))
    fvf -= fvf * discount

    ad_fee = total * float(ad_rate or 0) * (1 + AD_GST)
    return round(FIXED_FEE + fvf + ad_fee, 2)
