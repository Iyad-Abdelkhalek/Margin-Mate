"""eBay fee-promo wiring in the sale modal ("0% final value fees", "50% off").

The fee engine lives in app.js, so these assert the contract the JS implements:
a promo discounts the FINAL VALUE FEE only, GST is charged on the fee actually
payable, and the below-standard penalty / international surcharge survive it —
which is how eBay actually bills a promo.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
JS = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")


def test_fee_engine_accepts_a_discount():
    assert "fvfDiscount = 0 }" in JS
    # clamped to 0..1 so a stray value can't invert or over-credit the fee
    assert "Math.min(1, Math.max(0, parseFloat(fvfDiscount) || 0))" in JS


def test_discount_applies_to_the_final_value_fee_only():
    assert "const fvfBeforeDiscount = fvf;" in JS
    assert "const fvfDiscountAmount = fvf * fvfDiscount;" in JS
    assert "fvf -= fvfDiscountAmount;" in JS

    # penalty and international are computed AFTER the discount line, from
    # `total` — never from the discounted fvf — so a promo cannot wipe them
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "const penalty = belowStandard ? total * 0.055 : 0;" in body
    assert "const intlFee = intl          ? total * 0.03  : 0;" in body
    assert body.index("fvf -= fvfDiscountAmount;") < body.index("const penalty =")


def test_gst_is_charged_on_the_discounted_fee():
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    gst_line = next(l for l in body.splitlines() if "const gst" in l)
    assert "(fvf + penalty + intlFee) * 0.10" in gst_line
    # and gst comes after the discount was subtracted from fvf
    assert body.index("fvf -= fvfDiscountAmount;") < body.index("const gst")


def test_promo_options_cover_the_common_ebay_offers():
    assert "FEE_DISCOUNTS" in JS
    block = JS[JS.index("const FEE_DISCOUNTS"):JS.index("const FEE_DISCOUNTS") + 400]
    for pct in ("v: 0", "v: 50", "v: 100"):
        assert pct in block, pct
    assert "0% fees (free)" in block


def test_promo_is_wired_into_the_sale_modal():
    assert 'id="s-fee-discount"' in JS
    assert "function _onFeeDiscountChange" in JS
    assert "_onFeeDiscountChange," in JS                 # exported
    assert "fvfDiscount: _saleFeeDiscount / 100" in JS   # feeds the engine


def test_promo_resets_between_sales():
    """A promo on one sale must not silently carry into the next."""
    assert re.search(r"_saleFeesTouched = false;\s*\n\s*_saleFeeDiscount = 0;", JS)


def test_fee_still_saved_and_split_per_row():
    assert "fees:           perRowFees," in JS
    assert "const perRowFees" in JS
