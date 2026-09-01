"""The AU fee model in Python, used only when eBay does not report real fees.

The authoritative engine is in app.js and runs on every keystroke in the sale
modal; duplicating it is a deliberate trade against a round trip per character.
The parity test is what stops the two drifting -- which is how the Sales-card
bug happened, where the card omitted fees that every other figure subtracted.
"""
import pathlib
import re

import ebay_fees

JS = (pathlib.Path(__file__).resolve().parent.parent
      / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_basic_sale():
    # 0.30 fixed + 13.4% of 100.00
    assert ebay_fees.calculate(100.0) == 13.70


def test_the_high_band_applies_above_4000():
    # 0.30 + 13.4% of the first 4000 + 2.5% of the excess
    assert ebay_fees.calculate(5000.0) == round(0.30 + 4000 * 0.134 + 1000 * 0.025, 2)


def test_a_promoted_listing_adds_gst_on_top_of_the_ad_rate():
    """The ad rate is GST-EXCLUSIVE, unlike the final value fee."""
    base = ebay_fees.calculate(100.0)
    promoted = ebay_fees.calculate(100.0, ad_rate=0.03)
    assert round(promoted - base, 2) == round(100.0 * 0.03 * 1.10, 2)


def test_shipping_is_part_of_the_fee_base():
    """eBay charges its cut on what the buyer paid, postage included."""
    assert ebay_fees.calculate(100.0, shipping=10.0) == ebay_fees.calculate(110.0)


def test_a_promo_discounts_the_final_value_fee_only():
    """The fixed fee and the ad fee survive a promo; only the FVF is cut."""
    full = ebay_fees.calculate(100.0)
    half = ebay_fees.calculate(100.0, fvf_discount=0.5)
    assert round(full - half, 2) == round(100.0 * 0.134 * 0.5, 2)


def test_a_stray_discount_cannot_invert_the_fee():
    assert ebay_fees.calculate(100.0, fvf_discount=5.0) == 0.30      # clamped to 1
    assert ebay_fees.calculate(100.0, fvf_discount=-3.0) == 13.70    # clamped to 0


def test_nothing_sold_costs_nothing():
    assert ebay_fees.calculate(0) == 0.0


def test_python_and_js_agree_on_the_constants():
    """Drift between the two implementations must fail the build."""
    for name, value in (("EBAY_FIXED_FEE", ebay_fees.FIXED_FEE),
                        ("EBAY_BAND", ebay_fees.BAND),
                        ("EBAY_RATE_LOW", ebay_fees.RATE_LOW),
                        ("EBAY_RATE_HIGH", ebay_fees.RATE_HIGH),
                        ("EBAY_AD_GST", ebay_fees.AD_GST)):
        m = re.search(rf"const {name}\s*=\s*([\d.]+)", JS)
        assert m, f"{name} not found in app.js — did the JS engine get renamed?"
        assert float(m.group(1)) == value, \
            f"{name}: app.js has {m.group(1)}, ebay_fees has {value}"
