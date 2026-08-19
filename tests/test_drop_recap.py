"""The drop recap card — the shareable graphic after a cook.

The number that matters most is spend, and the rule behind it is the one worth
pinning: a cancelled order took a stock slot but not your money, so it counts
towards the stick rate and never towards spend.
"""
import io

import pytest

import app as flask_app
import drop_recap


def _order(db, number, status="confirmed", amount=100.0, qty=1,
           date="2026-08-11", merchant="Target", name="Prismatic Evolutions SPC"):
    db.save_order_record({
        "merchant": merchant, "order_number": number, "status": status,
        "item_description": name, "amount": amount, "quantity": qty,
        "order_date": date, "email_uid": f"u-{number}",
    }, [])


# ── the arithmetic ───────────────────────────────────────────────────────────

def test_spend_counts_only_the_orders_that_stuck(db):
    """You were never charged for a cancel. Including it would report money you
    didn't spend — and on a bad drop that's most of the card."""
    _order(db, "A1", "confirmed", amount=139.58)
    _order(db, "A2", "cancelled", amount=139.58)
    r = db.get_drop_recap("2026-08-11")
    assert r["orders"] == 2 and r["cancels"] == 1 and r["alive"] == 1
    assert r["spend"] == 139.58


def test_a_refund_counts_as_dead_too(db):
    _order(db, "B1", "refunded", amount=200.0)
    r = db.get_drop_recap("2026-08-11")
    assert r["cancels"] == 1 and r["alive"] == 0 and r["spend"] == 0


def test_stick_rate_is_alive_over_total(db):
    for i in range(3):
        _order(db, f"C{i}", "confirmed")
    for i in range(7):
        _order(db, f"D{i}", "cancelled")
    r = db.get_drop_recap("2026-08-11")
    assert r["orders"] == 10 and r["alive"] == 3
    assert r["stick_rate"] == 30.0


def test_an_empty_day_does_not_divide_by_zero(db):
    r = db.get_drop_recap("2026-08-11")
    assert r["orders"] == 0 and r["stick_rate"] == 0.0 and r["spend"] == 0
    assert r["products"] == []


def test_units_and_the_per_unit_price(db):
    """The reference card's $3,349.86 over 24 units is $139.58 each — retail."""
    _order(db, "E1", "confirmed", amount=1674.93, qty=12)
    _order(db, "E2", "confirmed", amount=1674.93, qty=12)
    r = db.get_drop_recap("2026-08-11")
    assert r["units"] == 24
    assert r["spend"] == 3349.86
    assert r["avg_unit"] == 139.58


def test_a_drop_is_one_day_unless_a_range_is_given(db):
    _order(db, "F1", date="2026-08-11")
    _order(db, "F2", date="2026-08-12")
    assert db.get_drop_recap("2026-08-11")["orders"] == 1
    assert db.get_drop_recap("2026-08-11", "2026-08-12")["orders"] == 2


def test_it_can_be_narrowed_to_one_retailer(db):
    _order(db, "G1", merchant="Target")
    _order(db, "G2", merchant="Kmart")
    r = db.get_drop_recap("2026-08-11", merchant="Target")
    assert r["orders"] == 1 and r["merchant"] == "Target"


# ── top products ─────────────────────────────────────────────────────────────

def test_products_are_ranked_by_units_and_exclude_cancels(db):
    _order(db, "H1", name="Big Seller", qty=24, amount=1000)
    _order(db, "H2", name="Small Seller", qty=2, amount=100)
    _order(db, "H3", name="Cancelled Thing", qty=99, amount=9999, status="cancelled")
    r = db.get_drop_recap("2026-08-11")
    names = [p["name"] for p in r["products"]]
    assert names[0] == "Big Seller"
    assert "Cancelled Thing" not in names, "a cancel never made it into your hands"


def test_the_same_product_from_two_retailers_stays_separate(db):
    """The badge on the card is per retailer, so merging them would mislabel it."""
    _order(db, "I1", merchant="Target", name="Same Thing", qty=2)
    _order(db, "I2", merchant="Kmart", name="Same Thing", qty=3)
    r = db.get_drop_recap("2026-08-11")
    assert {p["merchant"] for p in r["products"]} == {"Target", "Kmart"}


# ── the image ────────────────────────────────────────────────────────────────

def _stats(**over):
    base = {"since": "2026-08-11", "before": "2026-08-11", "merchant": None,
            "orders": 42, "cancels": 30, "alive": 12, "stick_rate": 28.6,
            "spend": 3349.86, "units": 24, "avg_unit": 139.58,
            "products": [{"name": "Pokémon SV 8.5 Prismatic Evolutions Super Premium "
                                  "Collection", "merchant": "Target",
                          "orders": 12, "units": 24, "spend": 3349.86}]}
    base.update(over)
    return base


def test_it_renders_a_real_png_at_a_fixed_size():
    from PIL import Image
    png = drop_recap.render(_stats(), {})
    img = Image.open(io.BytesIO(png))
    assert img.format == "PNG"
    assert img.size == (drop_recap.W, drop_recap.H)


def test_rendering_survives_an_empty_drop():
    """A day with nothing on it still has to produce a card, not an exception."""
    png = drop_recap.render(_stats(orders=0, cancels=0, alive=0, stick_rate=0.0,
                                   spend=0, units=0, avg_unit=0, products=[]), {})
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_a_missing_background_falls_back_instead_of_failing():
    png = drop_recap.render(_stats(), {"recap": {"background": "/nope/missing.jpg"}})
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_a_long_product_name_is_trimmed_not_overflowed():
    from PIL import ImageDraw, Image
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = drop_recap._font(21, bold=True)
    long_name = "Pokemon Trading Card Game 30th Celebration " * 4
    fitted = drop_recap._fit(d, long_name, font, 400)
    assert fitted.endswith("…") and d.textlength(fitted, font=font) <= 400


def test_a_stick_rate_over_100_cannot_overflow_the_bar():
    """Clamped, so bad data can't draw outside the panel."""
    png = drop_recap.render(_stats(stick_rate=250.0), {})
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


# ── routes ───────────────────────────────────────────────────────────────────

@pytest.fixture
def client(db):
    return flask_app.app.test_client()


def test_the_png_route_serves_an_image(client, db):
    _order(db, "J1", amount=139.58, qty=2)
    r = client.get("/api/recap.png?since=2026-08-11")
    assert r.status_code == 200
    assert r.mimetype == "image/png"
    assert r.data[:8] == b"\x89PNG\r\n\x1a\n"


def test_download_asks_the_browser_to_save_it(client, db):
    r = client.get("/api/recap.png?since=2026-08-11&download=1")
    assert "attachment" in r.headers["Content-Disposition"]
    assert "drop-recap-2026-08-11.png" in r.headers["Content-Disposition"]


def test_previewing_is_inline_so_it_shows_in_the_page(client, db):
    r = client.get("/api/recap.png?since=2026-08-11")
    assert r.headers["Content-Disposition"].startswith("inline")


def test_a_bad_date_is_refused(client, db):
    for bad in ("?since=11-08-2026", "?since=notadate", ""):
        assert client.get("/api/recap.png" + bad).status_code == 400


def test_the_stats_route_matches_the_card(client, db):
    _order(db, "K1", amount=100.0, qty=2)
    _order(db, "K2", status="cancelled", amount=100.0)
    body = client.get("/api/recap/stats?since=2026-08-11").get_json()
    assert body["spend"] == 100.0 and body["cancels"] == 1
    assert body["stick_rate"] == 50.0
