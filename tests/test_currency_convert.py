"""Foreign-currency orders are valued at the rate on the day they were placed.

Network is mocked throughout: the suite must not depend on an external FX API
being reachable, and a historical rate is a fixed fact anyway.
"""
import currency_convert as fx


def test_same_currency_needs_no_lookup_or_network(db, monkeypatch):
    monkeypatch.setattr(fx, "_fetch_rate", lambda *a: (_ for _ in ()).throw(
        AssertionError("must not hit the network for a same-currency order")))
    order = {"amount": 100.0, "currency": "AUD", "order_date": "2026-07-03"}
    assert fx.convert_order(db, order) is order


def test_foreign_order_is_converted_and_the_original_kept(db, monkeypatch):
    monkeypatch.setattr(fx, "_fetch_rate", lambda d, b, q: (0.82298, d))
    # margin 0 isolates the pure rate conversion; the margin has its own tests
    out = fx.convert_order(db, {"amount": 264.99, "currency": "NZD",
                                "order_date": "2026-07-03"},
                           cfg={"preferences": {"fx_margin_pct": 0}})
    assert out["amount"] == 218.08              # 264.99 x 0.82298
    assert out["currency"] == "AUD"
    # the source figures survive, so the conversion stays auditable
    assert out["original_amount"] == 264.99
    assert out["original_currency"] == "NZD"
    assert out["fx_rate"] == 0.82298


def test_rate_is_taken_from_the_order_date_not_today(db, monkeypatch):
    seen = {}

    def fake(date, base, quote):
        seen["date"] = date
        return 0.9, date

    monkeypatch.setattr(fx, "_fetch_rate", fake)
    fx.convert_order(db, {"amount": 10.0, "currency": "NZD", "order_date": "2024-01-15"})
    assert seen["date"] == "2024-01-15"


def test_rate_is_cached_so_the_api_is_hit_once(db, monkeypatch):
    calls = []

    def fake(date, base, quote):
        calls.append(date)
        return 0.82298, date

    monkeypatch.setattr(fx, "_fetch_rate", fake)
    for _ in range(3):
        fx.convert_order(db, {"amount": 100.0, "currency": "NZD",
                              "order_date": "2026-07-03"})
    assert len(calls) == 1
    assert db.get_fx_rate("2026-07-03", "NZD", "AUD") == 0.82298


def test_a_failed_lookup_leaves_the_order_intact(db, monkeypatch):
    """An FX outage must not lose the order or silently value NZD as AUD."""
    monkeypatch.setattr(fx, "_fetch_rate", lambda *a: (None, None))
    out = fx.convert_order(db, {"amount": 264.99, "currency": "NZD",
                                "order_date": "2026-07-03"})
    assert out["amount"] == 264.99
    assert out["currency"] == "NZD"             # not relabelled as AUD
    assert "fx_rate" not in out


def test_weekend_rate_is_cached_under_both_dates(db, monkeypatch):
    """ECB publishes on business days; a Sunday order resolves to Friday's rate
    and both dates are cached so the Sunday isn't re-fetched forever."""
    monkeypatch.setattr(fx, "_fetch_rate", lambda d, b, q: (0.8, "2026-07-03"))
    fx.convert_order(db, {"amount": 10.0, "currency": "NZD", "order_date": "2026-07-05"})
    assert db.get_fx_rate("2026-07-05", "NZD", "AUD") == 0.8   # requested (Sunday)
    assert db.get_fx_rate("2026-07-03", "NZD", "AUD") == 0.8   # effective (Friday)


def test_missing_or_malformed_inputs_are_ignored(db, monkeypatch):
    monkeypatch.setattr(fx, "_fetch_rate", lambda *a: (0.8, "2026-07-03"))
    # no amount to convert
    assert "fx_rate" not in fx.convert_order(db, {"currency": "NZD"})
    # unusable date
    assert fx.get_rate(db, "not-a-date", "NZD", "AUD") is None
    # same currency shortcut
    assert fx.get_rate(db, "2026-07-03", "AUD", "AUD") == 1.0


# ── the card's FX margin ─────────────────────────────────────────────────────

def test_margin_is_applied_on_top_of_the_mid_market_rate(db, monkeypatch):
    """Mid-market alone under-states the real cost: a genuine NZ$264.99 order
    settled at A$227.60 where mid-market said A$218.08."""
    monkeypatch.setattr(fx, "_fetch_rate", lambda d, b, q: (0.82298, d))
    order = {"amount": 264.99, "currency": "NZD", "order_date": "2026-07-03"}

    mid = fx.convert_order(db, order, cfg={"preferences": {"fx_margin_pct": 0}})
    assert mid["amount"] == 218.08

    real = fx.convert_order(db, order, cfg={"preferences": {"fx_margin_pct": 4.36}})
    assert real["amount"] == 227.59            # the bank charged 227.60


def test_both_rates_are_kept_so_the_figure_is_auditable(db, monkeypatch):
    monkeypatch.setattr(fx, "_fetch_rate", lambda d, b, q: (0.82298, d))
    out = fx.convert_order(db, {"amount": 100.0, "currency": "NZD",
                                "order_date": "2026-07-03"},
                           cfg={"preferences": {"fx_margin_pct": 4.0}})
    assert out["fx_mid_rate"] == 0.82298                      # what the ECB said
    assert out["fx_margin_pct"] == 4.0                        # what was added
    assert round(out["fx_rate"], 6) == round(0.82298 * 1.04, 6)   # what was used


def test_margin_defaults_and_is_clamped():
    assert fx.margin_pct(None) == fx.DEFAULT_FX_MARGIN_PCT
    assert fx.margin_pct({"preferences": {"fx_margin_pct": "junk"}}) == fx.DEFAULT_FX_MARGIN_PCT
    assert fx.margin_pct({"preferences": {"fx_margin_pct": -5}}) == 0.0
    assert fx.margin_pct({"preferences": {"fx_margin_pct": 500}}) == 15.0
