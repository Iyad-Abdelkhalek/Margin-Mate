"""Render a drop recap card as a PNG — the shareable graphic after a cook.

Drawn server-side with Pillow rather than screenshotted from the page, so the
output is a real file at exact dimensions that can be dropped straight into
Discord or a story, and it works with the app offline.

The background is whatever image the user points at in
`config.json["recap"]["background"]`, falling back to a generated gradient. No
artwork is bundled: the reference card used a museum painting and a Nintendo
character, and neither belongs in this repo.
"""
import io
import os
import sys

W, H = 1600, 900
PAD = 56

# Money & Ink, matched to the app's default theme.
INK = (11, 15, 12)
TEXT = (245, 243, 236)
MUTED = (150, 158, 152)
GREEN = (52, 227, 154)
RED = (224, 92, 76)
BLUE = (86, 156, 240)
GOLD = (231, 181, 60)


def _font(size, bold=False):
    """A real font if the OS has one, Pillow's bitmap default if not.

    Tried in order per platform; the default is unscalable and ugly, so it's a
    last resort rather than a choice.
    """
    from PIL import ImageFont
    if sys.platform == "darwin":
        names = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold
                 else "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "/System/Library/Fonts/Helvetica.ttc",
                 "/Library/Fonts/Arial.ttf"]
    elif sys.platform == "win32":
        base = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
        names = [os.path.join(base, "segoeuib.ttf" if bold else "segoeui.ttf"),
                 os.path.join(base, "arialbd.ttf" if bold else "arial.ttf")]
    else:
        names = ["/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf"
                 % ("-Bold" if bold else "")]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def _background(cfg):
    """The user's image cropped to fill, or a generated gradient."""
    from PIL import Image, ImageDraw, ImageFilter
    path = ((cfg or {}).get("recap") or {}).get("background")
    if path and os.path.exists(path):
        try:
            img = Image.open(path).convert("RGB")
            # Cover, not stretch: scale to fill then centre-crop, so the
            # picture keeps its proportions.
            scale = max(W / img.width, H / img.height)
            # Image.LANCZOS is a deprecated alias; Resampling is the modern home.
            lanczos = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize((max(W, int(img.width * scale)),
                             max(H, int(img.height * scale))), lanczos)
            left, top = (img.width - W) // 2, (img.height - H) // 2
            img = img.crop((left, top, left + W, top + H))
            # Darken, so white text stays readable over any photo.
            shade = Image.new("RGB", (W, H), INK)
            return Image.blend(img, shade, 0.55)
        except Exception:               # noqa: BLE001 - fall back to the gradient
            pass

    img = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)],
               fill=(int(11 + 8 * t), int(30 + 22 * t), int(20 + 14 * t)))
    return img.filter(ImageFilter.GaussianBlur(0.5))


def _panel(img, box, radius=22, alpha=42):
    """A frosted panel. Drawn on an overlay so it tints what's behind it."""
    from PIL import Image, ImageDraw
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rounded_rectangle(box, radius=radius, fill=(255, 255, 255, alpha),
                        outline=(255, 255, 255, 30), width=1)
    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


def _money(v):
    return f"${float(v or 0):,.2f}"


def _thumb(name, size=60):
    """The product's cached thumbnail as a rounded square, or None.

    A missing picture is the normal case, so every failure here — no URL, a
    dead CDN, a corrupt file — returns None and the row simply renders without
    one. A recap card must never fail to draw because of an image.
    """
    if not name:
        return None
    try:
        import database
        import product_images
        path = product_images.thumbnail(database, name)
        if not path or not os.path.exists(path):
            return None
        from PIL import Image, ImageDraw as _ID
        src = Image.open(path).convert("RGBA")
        # Letterbox onto white: product shots are all sorts of aspect ratios
        # and stretching them to a square looks obviously wrong.
        lanczos = getattr(Image, "Resampling", Image).LANCZOS
        src.thumbnail((size - 6, size - 6), lanczos)
        tile = Image.new("RGBA", (size, size), (255, 255, 255, 255))
        tile.paste(src, ((size - src.width) // 2, (size - src.height) // 2),
                   src if src.mode == "RGBA" else None)
        mask = Image.new("L", (size, size), 0)
        _ID.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=10, fill=255)
        tile.putalpha(mask)
        return tile
    except Exception:                       # noqa: BLE001 - never break the card
        return None


def _fit(draw, text, font, max_w):
    """Trim with an ellipsis until it fits — product names are long."""
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return (text or "") + "…"


def render(stats, cfg=None) -> bytes:
    """PNG bytes for one recap."""
    from PIL import ImageDraw
    cfg = cfg or {}
    rc = cfg.get("recap") or {}
    handle = rc.get("handle") or "Margin Mate"
    tagline = rc.get("tagline") or "Drop Recap"

    img = _background(cfg)

    # Panels first, then all the text on top of them.
    left_w = 520
    hero = (PAD, 150, PAD + left_w, 150 + 190)
    cell_w = (left_w - 20) // 2
    cells = [
        (PAD, 360, PAD + cell_w, 360 + 150),
        (PAD + cell_w + 20, 360, PAD + left_w, 360 + 150),
        (PAD, 530, PAD + cell_w, 530 + 150),
        (PAD + cell_w + 20, 530, PAD + left_w, 530 + 150),
    ]
    right = (PAD + left_w + 32, 150, W - PAD, H - 150)
    for box in [hero, *cells, right]:
        img = _panel(img, box)

    d = ImageDraw.Draw(img)
    f_hero = _font(64, bold=True)
    f_big = _font(40, bold=True)
    f_lbl = _font(17)
    f_head = _font(26, bold=True)
    f_name = _font(21, bold=True)
    f_small = _font(16)
    f_brand = _font(30, bold=True)

    # ── header ──
    d.text((PAD, 62), handle, font=f_brand, fill=TEXT)
    tw = d.textlength(tagline, font=f_head)
    d.text((W - PAD - tw, 70), tagline, font=f_head, fill=MUTED)

    # ── hero: what the drop cost ──
    d.text((hero[0] + 28, hero[1] + 26), "TOTAL SPEND", font=f_lbl, fill=MUTED)
    d.text((hero[0] + 28, hero[1] + 62), _money(stats["spend"]), font=f_hero, fill=TEXT)
    if stats.get("units"):
        d.text((hero[0] + 28, hero[1] + 146),
               f"{stats['units']} units · {_money(stats['avg_unit'])} each",
               font=f_small, fill=MUTED)

    # ── the four metrics ──
    metrics = [
        ("TOTAL ORDERS", str(stats["orders"]), TEXT),
        ("STICK RATE", f"{stats['stick_rate']}%", BLUE),
        ("CANCELS", str(stats["cancels"]), RED if stats["cancels"] else MUTED),
        ("ALIVE", str(stats["alive"]), GREEN),
    ]
    for box, (label, value, colour) in zip(cells, metrics):
        d.text((box[0] + 24, box[1] + 22), label, font=f_lbl, fill=MUTED)
        d.text((box[0] + 24, box[1] + 54), value, font=f_big, fill=colour)

    # Stick rate gets a bar: a percentage is easier to feel than to read.
    bar = cells[1]
    bx, by, bw = bar[0] + 24, bar[1] + 120, bar[2] - bar[0] - 48
    d.rounded_rectangle([bx, by, bx + bw, by + 6], radius=3, fill=(255, 255, 255, 40))
    filled = int(bw * min(100, max(0, stats["stick_rate"])) / 100)
    if filled:
        d.rounded_rectangle([bx, by, bx + filled, by + 6], radius=3, fill=BLUE)

    # ── top products ──
    d.text((right[0] + 30, right[1] + 26), "Top Products", font=f_head, fill=TEXT)
    y = right[1] + 82
    products = stats.get("products") or []
    if not products:
        d.text((right[0] + 30, y), "No surviving orders in this range.",
               font=f_small, fill=MUTED)
    for p in products[:6]:
        # The retailer's own photo, if the confirmation email carried one.
        x = right[0] + 30
        thumb = _thumb(p.get("name"))
        if thumb is not None:
            img.paste(thumb, (x, y - 2), thumb if thumb.mode == "RGBA" else None)
            d = ImageDraw.Draw(img)          # re-bind: paste replaced the pixels
            x += 78

        name_w = right[2] - x - 190
        merchant = (p.get("merchant") or "").upper()[:18]
        if merchant:
            mw = d.textlength(merchant, font=f_small) + 18
            d.rounded_rectangle([x, y - 2, x + mw, y + 24], radius=6, fill=(224, 92, 76))
            d.text((x + 9, y + 2), merchant, font=f_small, fill=TEXT)
        d.text((x, y + 34),
               _fit(d, p.get("name") or "(unnamed)", f_name, name_w),
               font=f_name, fill=TEXT)

        right_col = f"{p['orders']}"
        rw = d.textlength(right_col, font=f_big)
        d.text((right[2] - 150 - rw, y + 4), right_col, font=f_big, fill=TEXT)
        d.text((right[2] - 142, y + 20), "Orders", font=f_small, fill=MUTED)
        qty = f"Qty: {p['units']}"
        qw = d.textlength(qty, font=f_small)
        d.text((right[2] - 30 - qw, y + 46), qty, font=f_small, fill=BLUE)
        y += 108
        if y > right[3] - 60:
            break

    # ── footer ──
    when = (stats["since"] if stats["since"] == stats["before"]
            else f"{stats['since']} — {stats['before']}")
    d.text((PAD, H - 96), when, font=f_head, fill=MUTED)
    if stats.get("merchant"):
        d.text((PAD, H - 58), stats["merchant"], font=f_small, fill=MUTED)
    foot = rc.get("footer") or "Margin Mate"
    fw = d.textlength(foot, font=f_small)
    d.text((W - PAD - fw, H - 52), foot, font=f_small, fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
