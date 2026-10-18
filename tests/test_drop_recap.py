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
def client(db, tmp_path, monkeypatch):
    # Never the real config: with eBay keys in it, rendering would search eBay
    # for pictures and could rewrite config.json refreshing a token.
    monkeypatch.setattr(flask_app, "load_config", lambda: {"recap": {}})
    monkeypatch.setattr(flask_app, "save_config", lambda cfg: None)
    import product_images
    import recap_backgrounds
    monkeypatch.setattr(product_images, "_dir", lambda: str(tmp_path))
    monkeypatch.setattr(recap_backgrounds, "gif_dir", lambda: str(tmp_path))
    flask_app._RECAP_CACHE.clear()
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



# ── the animated card ────────────────────────────────────────────────────────
import recap_backgrounds


def _gif(raw):
    from PIL import Image, ImageSequence
    img = Image.open(io.BytesIO(raw))
    return img, [f.copy() for f in ImageSequence.Iterator(img)]


@pytest.mark.parametrize("bg", list(recap_backgrounds.BUILTIN))
def test_every_built_in_background_draws_a_loop(bg):
    frames = recap_backgrounds.frames(bg, 160, 128, 4)
    assert len(frames) == 4 and frames[0].size == (160, 128)
    assert frames[0].tobytes() != frames[2].tobytes()      # it moves


def test_the_gif_is_an_animated_card_at_its_size():
    img, frames = _gif(drop_recap.render_gif(_stats(), {}, bg="synthwave", size=(500, 400)))
    assert img.format == "GIF" and img.size == (500, 400)
    assert len(frames) == recap_backgrounds.FRAMES
    assert img.info.get("loop") == 0                         # loops forever


def test_the_gif_is_kept_under_its_budget(tmp_path, monkeypatch):
    """A long, busy GIF background is cut short rather than going over Discord's limit."""
    monkeypatch.setattr(recap_backgrounds, "gif_dir", lambda: str(tmp_path))
    bg = recap_backgrounds.add_gif(_noisy_gif(60), "busy")
    full = drop_recap.render_gif(_stats(), {}, bg=bg, size=(400, 320), budget=10**9)
    raw = drop_recap.render_gif(_stats(), {}, bg=bg, size=(400, 320), budget=len(full) // 2)
    assert len(raw) <= len(full) // 2
    assert 12 <= len(_gif(raw)[1]) < len(_gif(full)[1])


def _noisy_gif(n, size=(120, 96), border=0):
    """A GIF whose every frame is fresh noise -- the worst case to compress."""
    import os as _os
    from PIL import Image
    frames = []
    for _ in range(n):
        f = Image.frombytes("L", size, _os.urandom(size[0] * size[1])).convert("RGB")
        if border:
            framed = Image.new("RGB", (size[0] + 2 * border, size[1] + 3 * border), (0, 0, 0))
            framed.paste(f, (border, border))
            f = framed
        frames.append(f.convert("P"))
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=40, loop=0)
    return buf.getvalue()


def test_a_gifs_still_border_and_caption_are_cropped_away():
    """Meme GIFs come framed with a caption underneath; only the moving part is used."""
    from PIL import Image, ImageSequence
    raw = _noisy_gif(8, size=(100, 80), border=20)        # video at x 20-120, y 20-100; caption below
    frames = [f.convert("RGB") for f in ImageSequence.Iterator(Image.open(io.BytesIO(raw)))]
    l, t, r, b = recap_backgrounds._moving_box(frames)
    assert 20 <= l <= 34 and 20 <= t <= 34 and 104 <= r <= 120 and 84 <= b <= 100


def test_only_a_gif_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(recap_backgrounds, "gif_dir", lambda: str(tmp_path))
    buf = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (10, 10)).save(buf, format="PNG")
    with pytest.raises(ValueError):
        recap_backgrounds.add_gif(buf.getvalue(), "not a gif")


def test_added_gifs_are_listed_and_can_be_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(recap_backgrounds, "gif_dir", lambda: str(tmp_path))
    bg = recap_backgrounds.add_gif(_noisy_gif(3), "+0.1 sol")
    assert bg == "gif:0-1-sol"
    assert {"id": bg, "name": "+0.1 sol", "kind": "gif"} in recap_backgrounds.choices()
    assert recap_backgrounds.remove_gif(bg)
    assert all(c["kind"] == "builtin" for c in recap_backgrounds.choices())


@pytest.mark.parametrize("link,expected", [
    ("https://giphy.com/gifs/car-night-drift-3o7TKSjRrfIPjeiVyM", "https://media.giphy.com/media/3o7TKSjRrfIPjeiVyM/giphy.gif"),
    ("https://media.giphy.com/media/3o7TKSjRrfIPjeiVyM/giphy.webp", "https://media.giphy.com/media/3o7TKSjRrfIPjeiVyM/giphy.gif"),
    ("https://i.giphy.com/3o7TKSjRrfIPjeiVyM.gif", "https://media.giphy.com/media/3o7TKSjRrfIPjeiVyM/giphy.gif"),
    ("https://example.com/sick.gif", "https://example.com/sick.gif"),
])
def test_a_gif_link_is_resolved_to_the_gif_itself(link, expected):
    assert recap_backgrounds.resolve_gif_url(link) == expected


def test_the_card_carries_the_margin_mate_mark():
    """Bottom right, beside the stick rate: something is drawn there on every card."""
    layer = drop_recap._card(_stats(), {}, 1200, 960)
    corner = layer.crop((900, 780, 1150, 840)).getchannel("A")
    assert corner.getbbox() is not None


def test_the_title_and_the_delivered_split_reach_the_card():
    layer = drop_recap._card(_stats(delivered=3, pending=9), {}, 1200, 960, title="peak")
    bar = layer.crop((56, 868, 1144, 882))
    greens = sum(1 for p in bar.getdata() if p[3] > 200 and p[1] > 200 and p[0] < 120)
    oranges = sum(1 for p in bar.getdata() if p[3] > 200 and p[0] > 200 and 100 < p[1] < 200)
    assert oranges > greens > 0                               # 3 delivered of 12


# ── routes for the animated card ─────────────────────────────────────────────

def test_the_gif_route_serves_an_animation(client, db):
    _order(db, "G1", amount=139.58, qty=2)
    r = client.get("/api/recap.gif?since=2026-08-11&bg=warp")
    assert r.status_code == 200 and r.mimetype == "image/gif"
    assert r.data[:6] in (b"GIF89a", b"GIF87a")


def test_the_backgrounds_route_lists_the_built_ins(client):
    ids = [b["id"] for b in client.get("/api/recap/backgrounds").get_json()]
    assert ids[:5] == list(recap_backgrounds.BUILTIN)


def test_a_gif_can_be_uploaded_used_and_removed(client, db):
    r = client.post("/api/recap/backgrounds", data={"file": (io.BytesIO(_noisy_gif(4)), "drift.gif")},
                    content_type="multipart/form-data")
    assert r.status_code == 201
    bg = r.get_json()["id"]
    assert client.get(f"/api/recap.gif?since=2026-08-11&bg={bg}").status_code == 200
    assert client.delete(f"/api/recap/backgrounds/{bg}").status_code == 200


def test_a_gif_link_is_downloaded_and_added(client, monkeypatch):
    monkeypatch.setattr(recap_backgrounds, "download", lambda url: _noisy_gif(3))
    r = client.post("/api/recap/backgrounds", json={"url": "https://giphy.com/gifs/lambo-3o7TKSjRrfIPjeiVyM"})
    assert r.status_code == 201 and r.get_json()["id"].startswith("gif:")


def test_a_link_that_isnt_one_is_refused(client):
    assert client.post("/api/recap/backgrounds", json={"url": "not a link"}).status_code == 400



# ── a link to paste into Discord ─────────────────────────────────────────────
import gif_host


class _Resp:
    def __init__(self, body): self.body = body
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.body


def test_the_gif_is_uploaded_and_its_link_returned(monkeypatch):
    sent = {}

    def fake(req, timeout=None):
        sent.update(url=req.full_url, body=req.data)
        return _Resp(b"https://files.catbox.moe/abc123.gif")

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert gif_host.upload(b"GIF89a-x", "drop-recap.gif") == "https://files.catbox.moe/abc123.gif"
    assert sent["url"] == gif_host.CATBOX
    assert b'name="reqtype"\r\n\r\nfileupload' in sent["body"] and b"GIF89a-x" in sent["body"]


def test_a_three_day_link_goes_to_the_host_that_deletes_it(monkeypatch):
    sent = {}
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None: sent.update(url=req.full_url, body=req.data) or _Resp(b"https://litter.catbox.moe/x.gif"))
    gif_host.upload(b"GIF89a", "r.gif", keep="72h")
    assert sent["url"] == gif_host.LITTERBOX and b'name="time"\r\n\r\n72h' in sent["body"]


def test_anything_but_a_link_back_is_an_error(monkeypatch):
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp(b"File too large"))
    with pytest.raises(ValueError, match="link"):
        gif_host.upload(b"GIF89a", "r.gif")


def test_the_link_route_uploads_the_previewed_gif_once(client, db, monkeypatch):
    _order(db, "L1", amount=139.58, qty=2)
    uploads = []
    monkeypatch.setattr(gif_host, "upload", lambda data, name, keep="forever": uploads.append(data) or "https://files.catbox.moe/z.gif")
    flask_app._RECAP_LINKS.clear()
    for _ in range(2):
        r = client.post("/api/recap/link?since=2026-08-11&bg=warp")
        assert r.status_code == 200 and r.get_json()["url"] == "https://files.catbox.moe/z.gif"
    assert len(uploads) == 1                                  # asked twice, uploaded once
    assert uploads[0] == client.get("/api/recap.gif?since=2026-08-11&bg=warp").data


# ── saving it ────────────────────────────────────────────────────────────────

def test_download_saves_into_downloads_without_leaving_the_page(client, db, tmp_path, monkeypatch):
    """The desktop window is a web view: sent to the file it showed it full
    screen in place of the app and saved nothing. The server saves it instead."""
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(flask_app, "_downloads_dir", lambda: str(downloads))
    _order(db, "S1", amount=139.58, qty=2)
    first = client.post("/api/recap/save?since=2026-08-11&kind=gif").get_json()
    second = client.post("/api/recap/save?since=2026-08-11&kind=gif").get_json()
    assert first["name"] == "drop-recap-2026-08-11.gif"
    assert second["name"] == "drop-recap-2026-08-11 (2).gif"            # never overwrites
    assert (downloads / first["name"]).read_bytes()[:6] == b"GIF89a"
    png = client.post("/api/recap/save?since=2026-08-11&kind=png").get_json()
    assert (downloads / png["name"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_reveal_only_opens_a_saved_recap(client, tmp_path, monkeypatch):
    monkeypatch.setattr(flask_app, "_downloads_dir", lambda: str(tmp_path))
    opened = []
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda args: opened.append(args))
    (tmp_path / "drop-recap-2026-08-11.gif").write_bytes(b"GIF89a")
    assert client.post("/api/recap/reveal", json={"name": "drop-recap-2026-08-11.gif"}).status_code == 200
    assert client.post("/api/recap/reveal", json={"name": "../../etc/passwd"}).status_code == 404
    assert client.post("/api/recap/reveal", json={"name": "secrets.txt"}).status_code == 404
    assert len(opened) == 1


def test_the_download_button_never_navigates_the_window():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "app.js").read_text(encoding="utf-8")
    fn = js[js.index("async function recapDownload"):js.index("async function recapReveal")]
    assert "location.href" not in fn and "/api/recap/save" in fn
