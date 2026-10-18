"""Product pictures, taken from the retailer's own confirmation email.

The email is the source rather than an image search: it's the retailer's photo
of the exact thing bought, so it can't be the wrong variant, and there's no key
or scraping involved.

Nothing here should ever be able to break something more important. A missing
or dead picture is the normal case, so every path degrades to "no image".
"""
import email
import email.policy
import pathlib

import pytest

import product_images
import retailer_parsers as rp

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "emails"


def _parse(retailer):
    msg = email.message_from_bytes(
        (FIXTURES / retailer / "confirmed.eml").read_bytes(), policy=email.policy.default)
    return rp.find_parser(msg).parse(msg)


# ── capture ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("retailer,host", [
    ("toymate", "cdn11.bigcommerce.com"),
    ("nike", "static.nike.com"),
    ("mattel", "cdn.shopify.com"),
])
def test_the_product_image_is_taken_from_the_email(retailer, host):
    rec = _parse(retailer)
    url = rec.items[0].image_url
    assert url and host in url, f"{retailer} lost its product image"


def test_mattel_takes_the_ordered_item_not_a_recommendation():
    """The 'You May Also Like' block uses the same Shopify CDN, so the host
    can't separate them — position has to."""
    rec = _parse("mattel")
    url = rec.items[0].image_url
    msg = email.message_from_bytes(
        (FIXTURES / "mattel" / "confirmed.eml").read_bytes(), policy=email.policy.default)
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert html.index(url) < html.lower().index("you may also like")


def test_nike_does_not_grab_the_payment_logo_or_tracking_pixel():
    url = _parse("nike").items[0].image_url
    assert "visa" not in url.lower() and "awstrack" not in url.lower()


def test_a_multi_item_email_gets_no_image_rather_than_a_wrong_one():
    """Matching several pictures to several items needs DOM proximity. A
    product labelled with another product's photo is worse than no photo,
    especially on a card that gets posted publicly."""
    parser = rp.ToymateParser()

    class Rec:
        items = [rp.OrderItem(name="A"), rp.OrderItem(name="B")]

    parser._attach_image(Rec, "<img src='https://cdn11.bigcommerce.com/x/products/1/a.jpg'>")
    assert all(i.image_url is None for i in Rec.items)


# ── the cache ────────────────────────────────────────────────────────────────

def test_the_same_product_written_differently_shares_one_picture():
    """The retailer's wording and what the user typed into inventory differ by
    case and punctuation."""
    a = product_images.key_for("Pokemon TCG - 30th Celebration: Knock Out Collection")
    b = product_images.key_for("pokemon tcg  30th celebration knock out collection")
    assert a and a == b


def test_an_empty_name_has_no_key():
    assert product_images.key_for("") == ""
    assert product_images.key_for(None) == ""


def test_remembering_a_url_writes_nothing_to_disk(db, tmp_path, monkeypatch):
    """Ingestion runs on a schedule; it must not depend on a CDN answering."""
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    called = []
    monkeypatch.setattr(product_images, "_download", lambda u: called.append(u))

    assert product_images.remember(db, "Booster Box", "https://cdn/x.jpg", "Kmart")
    assert called == [], "remember() must never fetch"
    images = [f for f in tmp_path.iterdir() if f.suffix in (".jpg", ".jpeg", ".png")]
    assert images == [], "remember() must not write an image file"
    assert product_images.has_image(db, "Booster Box")


def test_a_working_thumbnail_is_not_replaced_by_a_fresher_link(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    product_images.remember(db, "Box", "https://cdn/first.jpg")
    key = product_images.key_for("Box")
    (tmp_path / f"{key}.jpg").write_bytes(b"cached")
    conn = db.get_conn()
    conn.execute("UPDATE product_images SET file = ? WHERE key = ?", (f"{key}.jpg", key))
    conn.commit(); conn.close()

    product_images.remember(db, "Box", "https://cdn/second.jpg")
    conn = db.get_conn()
    url = conn.execute("SELECT source_url FROM product_images WHERE key = ?",
                       (key,)).fetchone()["source_url"]
    conn.close()
    assert url == "https://cdn/first.jpg", "a working picture beats a newer link"


def test_a_dead_cdn_gives_no_picture_rather_than_an_error(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    monkeypatch.setattr(product_images, "_download", lambda u: None)
    product_images.remember(db, "Box", "https://cdn/gone.jpg")
    assert product_images.thumbnail(db, "Box") is None


def test_a_corrupt_download_does_not_raise(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    monkeypatch.setattr(product_images, "_download", lambda u: b"not an image")
    product_images.remember(db, "Box", "https://cdn/bad.jpg")
    assert product_images.thumbnail(db, "Box") is None


def test_an_unknown_product_is_simply_absent(db):
    assert product_images.thumbnail(db, "Never Seen") is None
    assert product_images.has_image(db, "Never Seen") is False


def test_a_downloaded_image_is_shrunk_and_cached(db, tmp_path, monkeypatch):
    import io
    from PIL import Image
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    big = io.BytesIO()
    Image.new("RGB", (2000, 1400), (200, 30, 30)).save(big, format="PNG")
    monkeypatch.setattr(product_images, "_download", lambda u: big.getvalue())

    product_images.remember(db, "Box", "https://cdn/big.png")
    path = product_images.thumbnail(db, "Box")
    assert path and Image.open(path).size <= product_images.THUMB

    # second call is served from disk, not re-fetched
    monkeypatch.setattr(product_images, "_download",
                        lambda u: pytest.fail("re-downloaded a cached image"))
    assert product_images.thumbnail(db, "Box") == path


# ── the card ─────────────────────────────────────────────────────────────────

def test_the_recap_still_renders_when_a_picture_is_broken(db, monkeypatch):
    import drop_recap
    monkeypatch.setattr(product_images, "thumbnail",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    png = drop_recap.render({
        "since": "2026-08-11", "before": "2026-08-11", "merchant": None,
        "orders": 1, "cancels": 0, "alive": 1, "stick_rate": 100.0,
        "spend": 10.0, "units": 1, "avg_unit": 10.0,
        "products": [{"name": "Box", "merchant": "Kmart", "orders": 1,
                      "units": 1, "spend": 10.0}],
    }, {})
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_the_route_404s_quietly_for_a_product_with_no_picture(db):
    import app as flask_app
    c = flask_app.app.test_client()
    assert c.get("/api/product-image?name=Nothing%20Here").status_code == 404
    assert c.get("/api/product-image").status_code == 404


def test_inventory_cards_ask_for_a_thumbnail_and_hide_it_when_missing():
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
          ).read_text(encoding="utf-8")
    assert "/api/product-image?name=" in js
    # without this, every product without a picture shows a broken-image icon
    assert 'onerror="this.remove()"' in js


def test_the_thumbnail_is_not_lazy_loaded():
    """loading="lazy" defers the request, so for an offscreen card the 404
    never arrives, onerror never fires, and an empty white tile sits on the
    card forever. Caught in the browser: currentSrc was "(never requested)"."""
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js"
          ).read_text(encoding="utf-8")
    block = js[js.index("const thumb ="):js.index("const thumb =") + 320]
    assert 'loading="lazy"' not in block


# ── the download itself ──────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status, content):
        self.status_code, self.content = status, content


def test_download_uses_curl_cffi_and_returns_the_bytes(monkeypatch):
    """Plain `requests` was never a dependency: every thumbnail raised
    ModuleNotFoundError on a fresh install."""
    from curl_cffi import requests as creq
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw, url=url)
        return _Resp(200, b"\x89PNG...")
    monkeypatch.setattr(creq, "get", fake_get)
    assert product_images._download("https://cdn.example/x.png") == b"\x89PNG..."
    assert seen["impersonate"] == "chrome"


def test_a_failed_or_oversized_download_is_no_picture_not_an_error(monkeypatch):
    from curl_cffi import requests as creq
    monkeypatch.setattr(creq, "get", lambda url, **kw: _Resp(404, b""))
    assert product_images._download("https://cdn.example/x.png") is None
    monkeypatch.setattr(creq, "get", lambda url, **kw: _Resp(200, b"x" * (product_images.MAX_BYTES + 1)))
    assert product_images._download("https://cdn.example/x.png") is None

    def boom(url, **kw):
        raise RuntimeError("network down")
    monkeypatch.setattr(creq, "get", boom)
    assert product_images._download("https://cdn.example/x.png") is None



# ── when the email had no picture: a web search ──────────────────────────────

def _results(*titles):
    return [{"title": t, "image": f"https://i.ebayimg.com/images/g/{i}/s-l225.jpg", "condition": "New"}
            for i, t in enumerate(titles)]


def test_the_search_result_that_names_the_product_is_chosen():
    urls = product_images.rank_images("Pokemon TCG: 30th Celebration Ultra-Premium Collection", _results(
        "Pokemon 151 Ultra Premium Collection",                       # a different set
        "Pokemon 30th Celebration Ultra Premium Collection UPC Sealed"))
    assert urls == ["https://i.ebayimg.com/images/g/1/s-l500.jpg"]   # and the sharper size


def test_a_different_team_or_a_lot_is_not_the_product():
    assert product_images.rank_images("Topps Winners Collection - Arsenal 2025/26", _results(
        "Topps Winners Collection Liverpool 2025/26",
        "Lot of 3 Topps Winners Collection Arsenal 2025/26",
        "2x Topps Winners Collection Arsenal")) == []


def test_find_uses_the_search_only_when_the_email_had_no_picture(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    monkeypatch.setattr(product_images, "_download", lambda u: _png_bytes())
    asked = []
    path = product_images.find(db, "Mega Evolution Elite Trainer Box", "Kmart",
                               search=lambda n: (asked.append(n), ["https://img/1.jpg"])[1])
    assert path and asked == ["Mega Evolution Elite Trainer Box"]
    # found now, so no second search
    product_images.find(db, "Mega Evolution Elite Trainer Box", search=lambda n: asked.append(n))
    assert len(asked) == 1


def test_a_product_nobody_has_a_photo_of_is_not_searched_on_every_render(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    asked = []
    for _ in range(3):
        assert product_images.find(db, "Obscure Thing", search=lambda n: asked.append(n) or []) is None
    assert len(asked) == 1


def test_an_email_picture_is_preferred_and_needs_no_search(db, tmp_path, monkeypatch):
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    monkeypatch.setattr(product_images, "_download", lambda u: _png_bytes())
    product_images.remember(db, "Mini Tin", "https://retailer/tin.jpg", "Kmart")
    def boom(name):
        raise AssertionError("searched despite an email picture")
    assert product_images.find(db, "Mini Tin", search=boom)


def _png_bytes():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()
