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
    assert "fvfDiscount = 0, severeBelowStandard, adRate, promoted }" in JS
    # clamped to 0..1 so a stray value can't invert or over-credit the fee
    assert "Math.min(1, Math.max(0, parseFloat(fvfDiscount) || 0))" in JS


def test_discount_applies_to_the_final_value_fee_only():
    assert "const fvfBeforeDiscount = fvf;" in JS
    assert "const fvfDiscountAmount = fvf * fvfDiscount;" in JS
    assert "fvf -= fvfDiscountAmount;" in JS

    # penalty and international are computed AFTER the discount line, from
    # `total` — never from the discounted fvf — so a promo cannot wipe them
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "const penalty = total * penaltyRate;" in body
    assert "const intlFee = intl ? total * 0.03 : 0;" in body
    assert body.index("fvf -= fvfDiscountAmount;") < body.index("const penalty =")


def test_rates_are_gst_inclusive_not_gst_on_top():
    """eBay's published AU rates already include GST (12.18182% ex-GST x 1.1 =
    13.4%). The old model added another 10% on top, overstating every fee."""
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "const gst = 0;" in body
    assert "(fvf + penalty + intlFee) * 0.10" not in body
    # the total is the sum of the components, with no GST uplift
    assert "const totalFees = fixedFee + fvf + penalty + intlFee + adFee;" in body
    assert "* 0.10" not in body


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


# ── May 2026 structure, validated against a real eBay invoice ───────────────

def test_fee_constants_match_the_may_2026_structure():
    assert "const EBAY_FIXED_FEE = 0.30;" in JS      # per order, Pro Starter
    assert "const EBAY_BAND      = 4000;" in JS
    assert "const EBAY_RATE_LOW  = 0.134;" in JS     # 12.18182% ex-GST x 1.1
    assert "const EBAY_RATE_HIGH = 0.025;" in JS     # was 2.4%, now 2.5%


def test_free_tier_pays_no_final_value_fee():
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert 'const isPro = plan === "pro";' in body
    assert "const fixedFee = isPro && total > 0 ? EBAY_FIXED_FEE : 0;" in body
    # the banded fee only accrues on the pro tier
    assert "if (isPro && total > 0) {" in body


def test_below_standard_escalates_after_four_months():
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "severeBelowStandard ? 0.066 : 0.055" in body


# ── Promoted Listings ad fee ────────────────────────────────────────────────
# Every listing in the user's store is promoted, so the ad rate is a store-wide
# setting rather than something typed per sale.

def test_ad_rate_is_stored_as_a_percent_and_used_as_a_fraction():
    """3 in settings, 0.03 in the engine - the classic place this goes wrong."""
    assert "function _adRate(pct)" in JS
    assert "Math.min(1, Math.max(0, (parseFloat(pct) || 0) / 100))" in JS
    assert "ad_rate:        _adRate(e.ad_rate_pct)," in JS


def test_ad_fee_is_charged_on_the_whole_sale_plus_gst():
    """Validated against a real eBay invoice: a $129.99 sale on a 3% ad rate is
    billed $4.29, not $3.90 — GST is added ON TOP of the ad rate, unlike the
    final value fee rates, which eBay already quotes GST-inclusive."""
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "const adFee = promoted ? total * adRate * (1 + EBAY_AD_GST) : 0;" in body
    assert "const EBAY_AD_GST    = 0.10;" in JS
    assert round(129.99 * 0.03 * 1.10, 2) == 4.29
    # and the whole invoice reconciles: $0.30 + 13.4% + the ad fee
    assert round(0.30 + 129.99 * 0.134, 2) == 17.72        # eBay "Transaction fees"
    assert round(0.30 + 129.99 * 0.134 + 129.99 * 0.033, 2) == 22.01


def test_ad_fee_is_in_the_total_and_survives_an_fvf_promo():
    """A '0% final value fees' promo doesn't touch the ad fee - it's a separate
    charge, so it must be added after the discount and computed from `total`."""
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    assert "const totalFees = fixedFee + fvf + penalty + intlFee + adFee;" in body
    assert body.index("fvf -= fvfDiscountAmount;") < body.index("const adFee =")


def test_the_free_tier_still_pays_the_ad_fee():
    """The ad fee isn't part of the final value fee, so it isn't gated on isPro."""
    body = JS[JS.index("function calcEbayFees"):JS.index("const planLabel")]
    ad_line = body[body.index("const adFee ="):]
    assert "isPro" not in ad_line.split("\n")[0]


def test_a_sale_ebay_did_not_attribute_can_drop_the_ad_fee():
    """Promoted Listings only bills when the sale came through the ad."""
    assert 'id="s-ebay-promoted"' in JS
    assert "const promoted = promotedEl ? promotedEl.checked : _ebaySelling.ad_rate > 0;" in JS


def test_the_ad_rate_is_saved_with_the_selling_plan():
    assert 'data.ad_rate_pct    = parseFloat(document.getElementById("ebay-ad-rate")?.value) || 0;' in JS
    import pathlib as _p
    app_py = (ROOT / "app.py").read_text(encoding="utf-8")
    assert '"below_standard_severe", "ad_rate_pct"' in app_py


def test_the_fee_calculator_can_override_the_store_rate():
    """A blank box means 'use my store rate'; a typed 0 means 'not promoted'."""
    assert 'adRate:        adEl && adEl.value !== "" ? _adRate(adEl.value) : undefined,' in JS


# ── Presales price the same way sales do ────────────────────────────────────
# The sale modal grew international / promoted / fee-promo controls; the
# presell and bundle modals only ever passed a price, so the same goods could
# be priced one way as a presale and another as the sale it turns into.

def _fn(name):
    """A function body, up to the next top-level one."""
    start = JS.index(f"function {name}(")
    return JS[start:JS.index("\n  function ", start + 1)]


def test_there_is_one_definition_of_the_fee_controls():
    assert "function ebayFeeOptionsHtml(" in JS
    assert "function readEbayFeeOptions(" in JS
    block = _fn("ebayFeeOptionsHtml")
    for control in ("-intl", "-promoted", "-discount"):
        assert control in block, control
    assert "FEE_DISCOUNTS.map" in block
    assert "adRateLabel(_ebaySelling.ad_rate)" in block


def test_both_presale_modals_render_the_controls():
    for prefix, modal in (("ps-ebay", "openPresellModal"), ("bl-ebay", "openBundleModal")):
        assert f'ebayFeeOptionsHtml("{prefix}"' in JS, prefix


def test_both_presale_modals_feed_them_to_the_engine():
    """Rendering the controls but not reading them would be worse than not
    having them — the numbers would silently ignore the checkbox."""
    for prefix, fn in (("ps-ebay", "_presellCalc"), ("bl-ebay", "_bundleCalc")):
        body = _fn(fn)
        assert f'readEbayFeeOptions("{prefix}")' in body, fn
        assert "...readEbayFeeOptions" in body, fn


def test_the_options_are_the_same_three_the_sale_modal_uses():
    sale = _fn("_renderSaleEbayFees")
    assert "intl" in sale and "promoted" in sale and "fvfDiscount" in sale
    shared = _fn("readEbayFeeOptions")
    for key in ("intl:", "promoted:", "fvfDiscount:"):
        assert key in shared, key


def test_a_missing_promoted_toggle_falls_back_to_the_store_default():
    """Same guard the sale modal has: reading `false` off a control that hasn't
    rendered yet would quietly drop the ad fee."""
    body = _fn("readEbayFeeOptions")
    assert "promotedEl ? promotedEl.checked : _ebaySelling.ad_rate > 0" in body


def test_the_controls_hide_when_the_sale_is_not_on_ebay():
    for fn, prefix in (("_presellCalc", "ps-ebay"), ("_bundleCalc", "bl-ebay")):
        body = _fn(fn)
        assert f'document.getElementById("{prefix}-wrap")' in body, fn
        assert 'style.display = isEbay ? "" : "none"' in body, fn


def test_the_bundle_fee_is_charged_on_the_whole_price_once():
    """A bundle sells as one listing, so the fixed fee applies once — charging
    per line would invent $0.30 per item."""
    body = _fn("_bundleCalc")
    assert "calcEbayFees({ salePrice: price," in body


def test_an_auto_filled_fee_says_what_it_is_made_of():
    assert "function ebayFeeSummary(" in JS
    body = _fn("ebayFeeSummary")
    assert "ad fee" in body and "international" in body and "off fees saves" in body
    for fn in ("_presellCalc", "_bundleCalc"):
        assert "ebayFeeSummary(f)" in _fn(fn), fn
