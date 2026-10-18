"""Render a drop recap card -- the shareable graphic after a cook.

Two forms of one card. An animated GIF, with a moving background behind dark
glass panels, which is what Discord plays inline; and a still PNG at full size.
Both are drawn server-side with Pillow, so the output is a real file at exact
dimensions, made offline.

The card itself -- panels, numbers, product rows, the watermark -- is drawn once
as a transparent layer and laid over every frame of the background, so a GIF
costs one card and thirty backgrounds, not thirty cards.

Backgrounds come from recap_backgrounds: five drawn in code, plus any GIF the
user has added. `config.json["recap"]["background"]` (a still image) still
works for the PNG when no background is chosen.
"""
import io
import os
import sys

import recap_backgrounds

W, H = 1200, 960        # the PNG; the GIF is drawn at 1000x800 to stay postable
GIF_SIZE = (1000, 800)
PAD = 56
ORANGE = (255, 150, 30)

TEXT = (247, 247, 250)
MUTED = (168, 176, 192)
GREEN = (60, 255, 160)
RED = (255, 92, 116)
BLUE = (96, 176, 255)
GOLD = (255, 205, 80)

# Retailer pills in roughly their own colours; anything else gets a stable pick.
_PILLS = {"kmart": (230, 40, 40), "jbhifi": (250, 215, 0), "jb hi-fi": (250, 215, 0), "bigw": (0, 120, 215),
          "big w": (0, 120, 215), "eb games": (220, 30, 50), "amazon": (255, 153, 0), "target": (204, 0, 0),
          "topps": (0, 90, 200), "nike": (240, 240, 240), "mattel creations": (235, 0, 120)}
_SPARE = [(155, 90, 255), (0, 200, 200), (255, 120, 60), (60, 200, 90), (255, 80, 160)]
# How a retailer is written on the card, where its internal name isn't how it's known.
_SHOWN = {"jbhifi": "JB HI-FI", "jbhifinz": "JB HI-FI NZ", "bigw": "BIG W", "ebgames": "EB GAMES",
          "mattel creations australia": "MATTEL", "mattel creations": "MATTEL"}


def _font(size, weight="regular", bold=None):
    """A real font if the OS has one, Pillow's bitmap default if not."""
    from PIL import ImageFont
    if bold:
        weight = "bold"
    sup = "/System/Library/Fonts/Supplemental/"
    if sys.platform == "darwin":
        names = {"heavy": [sup + "Arial Black.ttf", sup + "Impact.ttf", sup + "Arial Bold.ttf"],
                 "bold": [sup + "Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"],
                 "regular": [sup + "Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"]}[weight]
    elif sys.platform == "win32":
        base = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        names = [os.path.join(base, {"heavy": "ariblk.ttf", "bold": "arialbd.ttf", "regular": "arial.ttf"}[weight]),
                 os.path.join(base, "segoeuib.ttf" if weight != "regular" else "segoeui.ttf")]
    else:
        names = ["/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf" % ("" if weight == "regular" else "-Bold")]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def _money(v):
    return f"${float(v or 0):,.2f}"


def _fit(draw, text, font, max_w):
    """Trim with an ellipsis until it fits — product names are long."""
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return (text or "") + "…"


def _lanczos():
    from PIL import Image
    return getattr(Image, "Resampling", Image).LANCZOS


# ── product pictures ──────────────────────────────────────────────────────────

def _thumb_file(name, merchant=None):
    """The product's cached picture from its order email, or None."""
    if not name:
        return None
    try:
        import database
        import product_images
        return product_images.thumbnail(database, name)
    except Exception:                       # noqa: BLE001 - never break the card
        return None


def _tile(path, size, merchant):
    """A rounded product tile: the picture letterboxed on white, or the
    retailer's initials when there isn't one."""
    from PIL import Image, ImageDraw
    tile = None
    if path and os.path.exists(path):
        try:
            src = Image.open(path).convert("RGBA")
            src.thumbnail((size - 8, size - 8), _lanczos())
            tile = Image.new("RGBA", (size, size), (255, 255, 255, 255))
            tile.paste(src, ((size - src.width) // 2, (size - src.height) // 2), src)
        except Exception:                   # noqa: BLE001 - fall back to initials
            tile = None
    if tile is None:
        col = _pill_colour(merchant)
        tile = Image.new("RGBA", (size, size), tuple(int(c * 0.35) for c in col) + (255,))
        d = ImageDraw.Draw(tile)
        initials = "".join(w[0] for w in (merchant or "?").split()[:2]).upper()
        f = _font(int(size * 0.34), "heavy")
        tw = d.textlength(initials, font=f)
        d.text(((size - tw) / 2, size * 0.28), initials, font=f, fill=col)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=size // 6, fill=255)
    tile.putalpha(mask)
    return tile


def _pill_colour(merchant):
    m = (merchant or "").lower()
    return _PILLS.get(m) or _SPARE[sum(map(ord, m)) % len(_SPARE)]


# ── the card layer ────────────────────────────────────────────────────────────

def _glow_text(layer, xy, text, font, fill, glow, radius):
    """Text with a neon halo: a blurred copy underneath the crisp one."""
    from PIL import Image, ImageDraw, ImageFilter
    halo = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    ImageDraw.Draw(halo).text(xy, text, font=font, fill=glow + (230,))
    halo = halo.filter(ImageFilter.GaussianBlur(radius))
    layer.alpha_composite(halo)
    layer.alpha_composite(halo)
    ImageDraw.Draw(layer).text(xy, text, font=font, fill=fill)


def _brand(layer, right, mid, s):
    """The Margin Mate mark: the app icon and its name, ending at `right`."""
    from PIL import Image, ImageDraw
    size = int(46 * s)
    f = _font(int(27 * s), "heavy")
    d = ImageDraw.Draw(layer)
    label = "Margin Mate"
    x = right - d.textlength(label, font=f)
    logo = None
    for base in (None, os.path.dirname(os.path.abspath(__file__))):
        try:
            if base is None:
                import paths
                base = paths.get_resource_dir()
            logo = Image.open(os.path.join(base, "static", "logo.png")).convert("RGBA")
            break
        except Exception:                   # noqa: BLE001 - the name alone still marks it
            continue
    if logo is not None:
        logo = logo.resize((size, size), _lanczos())
        layer.alpha_composite(logo, (int(x - size - 12 * s), int(mid - size / 2)))
    _glow_text(layer, (x, mid - f.size * 0.62), label, f, (255, 255, 255, 240), (0, 0, 0), max(2, int(6 * s)))
    return x - (size + 24 * s if logo is not None else 0)


def _when(stats):
    """"23 Sep 2026 – 8 Oct 2026", or one date for a one-day drop."""
    from datetime import date
    def fmt(v):
        try:
            d = date.fromisoformat(str(v)[:10])
            return f"{d.day} {d.strftime('%b %Y')}"
        except ValueError:
            return str(v)
    a, b = fmt(stats["since"]), fmt(stats["before"])
    return a if a == b else f"{a} – {b}"


def _card(stats, cfg, w, h, image_for=None, title=None):
    """The card as a transparent layer at w x h, laid out in 1200-wide units."""
    from PIL import Image, ImageDraw
    s = w / 1200
    S = lambda v: int(round(v * s))           # noqa: E731
    rc = (cfg or {}).get("recap") or {}
    handle = (rc.get("handle") or "").strip()
    title = (title or "").strip() or handle or "Cop Recap"
    image_for = image_for or _thumb_file

    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow = (0, 0, 0)
    f_title, f_date = _font(S(58), "heavy"), _font(S(25))
    f_spend, f_name = _font(S(70), "heavy"), _font(S(26), "bold")
    f_shop, f_units = _font(S(20)), _font(S(36), "heavy")
    f_small, f_pill = _font(S(18)), _font(S(18), "heavy")
    f_foot, f_foot_b = _font(S(24)), _font(S(24), "bold")

    # ── who, when, how much ──
    _glow_text(layer, (S(PAD), S(38)), title, f_title, TEXT, shadow, S(8))
    _glow_text(layer, (S(PAD), S(120)), _when(stats), f_date, MUTED, shadow, S(5))
    spend = stats["spend"] or 0
    spend_txt = f"${spend:,.0f}" if spend >= 1000 else _money(spend)
    _glow_text(layer, (S(PAD - 2), S(150)), spend_txt, f_spend, TEXT, GREEN, S(12))
    d = ImageDraw.Draw(layer)
    tag = "COP RECAP"
    if title.upper() != tag:                   # a named drop still says what the card is
        tw = d.textlength(tag, font=f_pill)
        d.rounded_rectangle([w - S(PAD) - tw - S(28), S(50), w - S(PAD), S(84)], radius=S(17), fill=GREEN + (255,))
        d.text((w - S(PAD) - tw - S(14), S(56)), tag, font=f_pill, fill=(6, 10, 8))
    if stats.get("units"):
        u = f"{stats['units']} units · {_money(stats['avg_unit'])} each"
        uw = d.textlength(u, font=f_date)
        _glow_text(layer, (w - S(PAD) - uw, S(186)), u, f_date, MUTED, shadow, S(5))

    # ── what stuck, on glass ──
    products = (stats.get("products") or [])[:6]
    row_h = S(84)
    box = (S(44), S(262), w - S(44), S(262) + S(28) + max(1, len(products)) * row_h)
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(box, radius=S(24), fill=(6, 6, 14, 205), outline=(255, 255, 255, 40), width=max(1, S(2)))
    if not products:
        d.text((box[0] + S(28), box[1] + S(40)), "Nothing stuck in this range.", font=f_name, fill=MUTED)
    tsize = S(64)
    for i, p in enumerate(products):
        y = box[1] + S(14) + i * row_h
        if i:
            d.line([box[0] + S(24), y - S(4), box[2] - S(24), y - S(4)], fill=(255, 255, 255, 22), width=1)
        x = box[0] + S(22)
        tile = _tile(image_for(p.get("name"), p.get("merchant")), tsize, p.get("merchant"))
        layer.alpha_composite(tile, (x, y + S(6)))
        d = ImageDraw.Draw(layer)
        x += tsize + S(22)
        units = f"×{p['units']}"
        uw = d.textlength(units, font=f_units)
        d.text((x, y + S(6)), _fit(d, p.get("name") or "(unnamed)", f_name, box[2] - x - uw - S(60)),
               font=f_name, fill=TEXT)
        raw = p.get("merchant") or ""
        shop = _SHOWN.get(raw.lower().replace(" ", "")) or _SHOWN.get(raw.lower()) or raw
        col = _pill_colour(raw)
        icon = S(22)
        d.rounded_rectangle([x, y + S(44), x + icon, y + S(44) + icon], radius=S(5), fill=col + (255,))
        light = 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2] > 150
        ini = (shop[:1] or "?").upper()
        iw = d.textlength(ini, font=f_pill)
        d.text((x + (icon - iw) / 2, y + S(45)), ini, font=f_pill, fill=(10, 10, 10) if light else TEXT)
        d.text((x + icon + S(10), y + S(44)), shop, font=f_shop, fill=MUTED)
        _glow_text(layer, (box[2] - S(26) - uw, y + S(8)), units, f_units, TEXT, GREEN, S(7))
        d = ImageDraw.Draw(layer)
        if p.get("orders", 0) > 1:
            o = f"{p['orders']} orders"
            ow = d.textlength(o, font=f_small)
            d.text((box[2] - S(26) - ow, y + S(52)), o, font=f_small, fill=MUTED)

    # ── how it went ──
    fy = h - S(150)
    x = S(PAD)
    _glow_text(layer, (x, fy), "Stick ", f_foot, MUTED, shadow, S(5))
    d = ImageDraw.Draw(layer)
    x += d.textlength("Stick ", font=f_foot)
    _glow_text(layer, (x, fy), f"{stats['stick_rate']:.1f}%", f_foot_b, TEXT, shadow, S(5))
    d = ImageDraw.Draw(layer)
    x += d.textlength(f"{stats['stick_rate']:.1f}%", font=f_foot_b)
    if stats.get("cancels"):
        _glow_text(layer, (x, fy), f"  ·  {stats['cancels']} cancelled", f_foot, MUTED, shadow, S(5))
    left_of_brand = _brand(layer, w - S(PAD), fy + S(14), s)
    if handle and handle != title:
        d = ImageDraw.Draw(layer)
        hw = d.textlength(handle, font=f_foot)
        _glow_text(layer, (left_of_brand - hw - S(24), fy), handle, f_foot, TEXT, shadow, S(5))

    d = ImageDraw.Draw(layer)
    by, bx0, bx1 = h - S(92), S(PAD), w - S(PAD)
    delivered, pending = stats.get("delivered", 0) or 0, stats.get("pending", 0) or 0
    d.rounded_rectangle([bx0, by, bx1, by + S(14)], radius=S(7), fill=(255, 255, 255, 50))
    if delivered + pending:
        split = bx0 + int((bx1 - bx0) * delivered / (delivered + pending))
        if pending:
            d.rounded_rectangle([bx0, by, bx1, by + S(14)], radius=S(7), fill=ORANGE + (255,))
        if delivered:
            d.rounded_rectangle([bx0, by, max(bx0 + S(14), split), by + S(14)], radius=S(7), fill=GREEN + (255,))
    ly = h - S(58)
    x = S(PAD)
    for label, n, col in (("Delivered", delivered, GREEN), ("Pending", pending, ORANGE)):
        d.ellipse([x, ly + S(6), x + S(14), ly + S(20)], fill=col + (255,))
        x += S(24)
        _glow_text(layer, (x, ly), label, f_foot, TEXT, shadow, S(4))
        d = ImageDraw.Draw(layer)
        x += d.textlength(label, font=f_foot) + S(12)
        _glow_text(layer, (x, ly), str(n), f_foot_b, col, shadow, S(4))
        d = ImageDraw.Draw(layer)
        x += d.textlength(str(n), font=f_foot_b) + S(36)
    return layer


# ── putting it together ───────────────────────────────────────────────────────

def _shade(frame):
    """Darken the background and vignette its edges, so the card stays readable over anything."""
    from PIL import Image, ImageDraw, ImageFilter
    w, h = frame.size
    key = (w, h)
    if key not in _VIGNETTE:
        m = Image.new("L", (w // 8, h // 8), 0)
        ImageDraw.Draw(m).ellipse([-w // 40, -h // 30, w // 8 + w // 40, h // 8 + h // 30], fill=255)
        _VIGNETTE[key] = m.filter(ImageFilter.GaussianBlur(w // 70)).resize((w, h), _lanczos())
    dim = Image.blend(frame, Image.new("RGB", (w, h)), 0.42)
    return Image.composite(dim, Image.blend(dim, Image.new("RGB", (w, h)), 0.6), _VIGNETTE[key])


_VIGNETTE = {}


def _still_background(cfg, w, h):
    """The user's still image from config, cropped to fill, or None."""
    from PIL import Image
    path = ((cfg or {}).get("recap") or {}).get("background")
    if not path or not os.path.exists(path):
        return None
    try:
        img = Image.open(path).convert("RGB")
        scale = max(w / img.width, h / img.height)
        img = img.resize((max(w, int(img.width * scale)), max(h, int(img.height * scale))), _lanczos())
        left, top = (img.width - w) // 2, (img.height - h) // 2
        return img.crop((left, top, left + w, top + h))
    except Exception:                       # noqa: BLE001 - fall back to a built-in
        return None


def _frame_bg(bg, cfg, w, h, n):
    if not bg:
        still = _still_background(cfg, w, h)
        if still is not None:
            return [still]
        bg = "synthwave"
    try:
        return recap_backgrounds.frames(bg, w, h, n)
    except Exception:                       # noqa: BLE001 - a broken GIF must not break the card
        return recap_backgrounds.frames("synthwave", w, h, n)


def render(stats, cfg=None, bg=None, image_for=None, title=None) -> bytes:
    """The still card as PNG bytes, at 1600x900, over the first frame of `bg`."""
    frame = _frame_bg(bg, cfg, W, H, 1)[0]
    card = _card(stats, cfg, W, H, image_for, title)
    out = _shade(frame).convert("RGBA")
    out.alpha_composite(card)
    buf = io.BytesIO()
    out.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


GIF_BUDGET = 9.5 * 1024 * 1024      # under Discord's 10 MB upload limit
GIF_MAX_FRAMES = 150                # a user GIF's own loop, up to 12 seconds


def _encode(frames, ms):
    """Frames as GIF bytes: one shared palette, no dithering, changed pixels only.

    Dither noise changes every pixel every frame, which is what makes a GIF of
    a moving background balloon. And each frame after the first carries only
    what changed: an unchanged pixel becomes the transparent index and the frame
    underneath shows through, so the still card costs almost nothing.
    """
    from PIL import Image, ImageChops
    w, h = frames[0].size
    picks = frames[:: max(1, len(frames) // 6)][:6]
    sample = Image.new("RGB", (w // 2, (h // 2) * len(picks)))
    for i, f in enumerate(picks):
        sample.paste(f.resize((w // 2, h // 2)), (0, i * (h // 2)))
    palette = sample.quantize(colors=255, method=getattr(Image, "Quantize", Image).MEDIANCUT)
    none = getattr(Image, "Dither", Image).NONE
    full = [f.quantize(palette=palette, dither=none) for f in frames]
    pal = full[0].getpalette()[:765] + [0, 0, 0]
    out = [full[0]]
    for prev, cur in zip(full, full[1:]):
        same = ImageChops.difference(Image.frombytes("L", cur.size, cur.tobytes()),
                                     Image.frombytes("L", prev.size, prev.tobytes())).point(lambda v: 255 if v == 0 else 0)
        delta = cur.copy()
        delta.paste(255, mask=same)
        delta.putpalette(pal)
        out.append(delta)
    out[0].putpalette(pal)
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:], duration=ms,
                loop=0, disposal=1, transparency=255, optimize=False)
    return buf.getvalue()


def render_gif(stats, cfg=None, bg="synthwave", image_for=None, size=GIF_SIZE, budget=GIF_BUDGET,
               title=None) -> bytes:
    """The animated card as GIF bytes, kept under `budget`.

    A built-in background is one 2.4-second loop. A user's GIF plays its own
    length; if that would come out over budget the loop is ended early rather
    than slowed down, because a choppy clip looks worse than a shorter one.
    """
    from PIL import Image, ImageFilter
    w, h = size
    card = _card(stats, cfg, w, h, image_for, title)
    ms = recap_backgrounds.FRAME_MS
    n = GIF_MAX_FRAMES if (bg or "").startswith("gif:") else recap_backgrounds.FRAMES
    bg_frames = _frame_bg(bg, cfg, w, h, n)
    # Behind the panels: a frosted still of the background rather than the
    # moving one. The panels are nearly opaque so the motion barely showed
    # there anyway, and holding them still is what lets each frame store only
    # the open space around them -- a fraction of the size.
    under = card.getchannel("A").point(lambda a: 255 if a >= 200 else 0)
    frost = _shade(bg_frames[0]).filter(ImageFilter.GaussianBlur(max(4, w // 60)))
    frost = Image.blend(frost, Image.new("RGB", frost.size), 0.45)
    frames = []
    for f in bg_frames:
        out = _shade(f)
        out.paste(frost, mask=under)
        out = out.convert("RGBA")
        out.alpha_composite(card)
        frames.append(out.convert("RGB"))
    data = _encode(frames, ms)
    for _ in range(3):                      # the estimate is close, not exact
        if len(data) <= budget or len(frames) <= 12:
            break
        frames = frames[:max(12, min(len(frames) - 1, int(len(frames) * budget / len(data) * 0.92)))]
        data = _encode(frames, ms)
    return data
