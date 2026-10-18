"""Animated backgrounds for the drop recap.

Five are drawn here in code -- fire, plasma, a hyperspace jump, falling money
and a synthwave grid -- so the card has something loud behind it out of the box
with no artwork that belongs to anyone else. Any GIF the user adds sits beside
them in the data folder.

Every built-in loops seamlessly: whatever moves is a whole number of periods
across the loop, so the last frame runs straight back into the first. Drawn at
a fraction of the card's size and scaled up, which is both what keeps them
quick in plain Python and what gives them their soft glow.
"""
import io
import math
import os
import random
import re

import paths

FRAMES = 30            # one loop: 30 frames at 80ms is 2.4s
FRAME_MS = 80
GIF_DIR = "recap-backgrounds"
MAX_GIF_BYTES = 15 * 1024 * 1024

BUILTIN = {
    "inferno": "Inferno",
    "plasma": "Neon plasma",
    "warp": "Hyperspace",
    "money": "Money rain",
    "synthwave": "Synthwave",
}


def _pil():
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    return Image, ImageChops, ImageDraw, ImageFilter


def _lanczos():
    Image = _pil()[0]
    return getattr(Image, "Resampling", Image).LANCZOS


def _bicubic():
    Image = _pil()[0]
    return getattr(Image, "Resampling", Image).BICUBIC


def _bloom(img, radius=10, strength=0.9):
    """Light bleeding into the dark around it -- what makes neon read as neon."""
    Image, ImageChops, _, ImageFilter = _pil()
    glow = img.filter(ImageFilter.GaussianBlur(radius))
    if strength < 1:
        glow = Image.blend(Image.new("RGB", img.size), glow, strength)
    return ImageChops.screen(img, glow)


# ── the built-ins ─────────────────────────────────────────────────────────────

def _inferno(w, h, n):
    """The classic fire effect: heat rises from the bottom row and cools as it goes."""
    Image = _pil()[0]
    gw, gh = 240, 135
    pal = [(7, 7, 7), (31, 7, 7), (47, 15, 7), (71, 15, 7), (87, 23, 7), (103, 31, 7), (119, 31, 7),
           (143, 39, 7), (159, 47, 7), (175, 63, 7), (191, 71, 7), (199, 71, 7), (223, 79, 7),
           (223, 87, 7), (223, 87, 7), (215, 95, 7), (215, 95, 7), (215, 103, 15), (207, 111, 15),
           (207, 119, 15), (207, 127, 15), (207, 135, 23), (199, 135, 23), (199, 143, 23),
           (199, 151, 31), (191, 159, 31), (191, 159, 31), (191, 167, 39), (191, 167, 39),
           (191, 175, 47), (183, 175, 47), (183, 183, 47), (183, 183, 55), (207, 207, 111),
           (223, 223, 159), (239, 239, 199), (255, 255, 255)]
    top = len(pal) - 1
    rng = random.Random(7)
    fire = [[0] * gw for _ in range(gh)]
    fire[gh - 1] = [top] * gw
    flat = [c for rgb in pal for c in rgb] + [0] * (768 - 3 * len(pal))

    ticks = [0]

    def step():
        # The heat underneath swells and fades in patches that drift along, so
        # the flames come up in tongues rather than as one even wall.
        t = ticks[0]
        ticks[0] += 1
        fire[gh - 1] = [top if (math.sin(x / 9 + t / 5) + math.sin(x / 23 - t / 9)
                                + 0.6 * math.sin(x / 4.3 + t / 3)) > -0.4 else top - 14
                        for x in range(gw)]
        for y in range(1, gh):
            row, up = fire[y], fire[y - 1]
            for x in range(gw):
                v = row[x]
                if v == 0:
                    up[x] = 0
                    continue
                r = rng.randint(0, 3)
                q = rng.random()
                cool = 0 if q < 0.5 else (1 if q < 0.9 else 2)
                up[max(0, min(gw - 1, x - r + 1))] = max(0, v - cool)

    for _ in range(60):
        step()
    frames = []
    for _ in range(n):
        step()
        img = Image.new("P", (gw, gh))
        img.putpalette(flat)
        img.putdata([v for row in fire for v in row])
        from PIL import ImageFilter
        small = img.convert("RGB").filter(ImageFilter.GaussianBlur(0.8))
        frames.append(_bloom(small.resize((w, h), _bicubic()), 16, 0.8))
    return frames


def _plasma(w, h, n):
    """Interfering sine waves through a neon palette; every phase is one full turn per loop."""
    Image = _pil()[0]
    gw, gh = 160, 90
    # Hand-picked stops rather than a hue sweep, which wanders through mud.
    stops = [(24, 0, 64), (120, 0, 200), (255, 20, 190), (255, 140, 240), (40, 220, 255),
             (30, 60, 220), (24, 0, 64)]
    pal = []
    for i in range(256):
        t = i / 256 * (len(stops) - 1)
        a, b = stops[int(t)], stops[int(t) + 1]
        k = t - int(t)
        pal.append(tuple(int(a[c] + (b[c] - a[c]) * k) for c in range(3)))
    frames = []
    for f in range(n):
        p = 2 * math.pi * f / n
        data = []
        for y in range(gh):
            for x in range(gw):
                v = (math.sin(x / 13 + p) + math.sin(y / 9 - p)
                     + math.sin((x + y) / 17 + p) + math.sin(math.hypot(x - 80, y - 45) / 8 - 2 * p))
                data.append(pal[int((v + 4) / 8 * 255) & 255])
        img = Image.new("RGB", (gw, gh))
        img.putdata(data)
        frames.append(_bloom(img.resize((w, h), _bicubic()), 12, 0.6))
    return frames


def _warp(w, h, n):
    """A jump to hyperspace: stars stream past, each covering its depth once per loop."""
    Image, _, ImageDraw, _ = _pil()
    rng = random.Random(3)
    cx, cy, focal = w / 2, h / 2, w * 0.42
    stars = [(rng.uniform(-1, 1), rng.uniform(-1, 1) * h / w, rng.random(),
              rng.choice([(150, 200, 255), (200, 160, 255), (255, 255, 255), (120, 255, 230)]))
             for _ in range(420)]
    frames = []
    for f in range(n):
        img = Image.new("RGB", (w, h), (4, 2, 18))
        d = ImageDraw.Draw(img)
        for k in range(12, 0, -1):             # a soft core, brightest where the stars come from
            rr = w * 0.03 * k
            c = int(48 - 3.5 * k)
            d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(c // 2, c // 4, c + 10))
        for x, y, z0, col in stars:
            z = (z0 - f / n) % 1.0 + 0.04
            z1 = z + 0.07
            sx, sy = cx + x / z * focal * 0.25, cy + y / z * focal * 0.25
            ex, ey = cx + x / z1 * focal * 0.25, cy + y / z1 * focal * 0.25
            k = max(0.0, min(1.0, 1.1 - z))
            d.line([ex, ey, sx, sy], fill=tuple(int(c * k) for c in col), width=max(1, int(4 * k)))
        frames.append(_bloom(img, 9, 1.0))
    return frames


def _font(size):
    from PIL import ImageFont
    for n in ("/System/Library/Fonts/Supplemental/Arial Black.ttf", "/System/Library/Fonts/Supplemental/Impact.ttf",
              "C:\\Windows\\Fonts\\ariblk.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(n, size)
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def _money(w, h, n):
    """Dollar signs raining down; each falls a whole number of screen heights per loop."""
    Image, _, ImageDraw, _ = _pil()
    rng = random.Random(11)
    tiles = {}
    for size in (34, 54, 80, 120):
        f = _font(size)
        t = Image.new("RGBA", (int(size * 0.9), int(size * 1.35)), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((size * 0.08, 0), "$", font=f, fill=(90, 255, 160, 255))
        tiles[size] = [t.rotate(a, resample=_bicubic(), expand=True) for a in (-24, -10, 0, 12, 26)]
    span = h + 200
    drops = [(rng.uniform(-60, w), rng.uniform(0, span), rng.choice([1, 1, 2, 3]), rng.choice(list(tiles)),
              rng.randrange(5)) for _ in range(90)]
    drops.sort(key=lambda d: d[3])            # small and far behind, big and near in front
    frames = []
    for f in range(n):
        img = Image.new("RGB", (w, h))
        d = ImageDraw.Draw(img)
        for y in range(0, h, 4):
            t = y / h
            d.rectangle([0, y, w, y + 4], fill=(int(2 + 6 * t), int(18 + 30 * t), int(10 + 14 * t)))
        for x, y0, laps, size, rot in drops:
            y = (y0 + laps * span * f / n) % span - 200
            tile = tiles[size][rot]
            if size < 60:                      # the far ones, dimmer
                tile = tile.copy()
                tile.putalpha(tile.getchannel("A").point(lambda a: a * 55 // 100))
            img.paste(tile, (int(x), int(y)), tile)
        frames.append(_bloom(img, 10, 0.9))
    return frames


def _synthwave(w, h, n):
    """A striped sun over a neon grid running toward you, one grid square per loop."""
    Image, _, ImageDraw, _ = _pil()
    rng = random.Random(5)
    hz = int(h * 0.56)
    sky = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(sky)
    for y in range(hz):
        t = y / hz
        d.line([(0, y), (w, y)], fill=(int(18 + 120 * t), int(4 + 10 * t), int(46 + 60 * (1 - t))))
    for _ in range(140):
        sx, sy = rng.randrange(w), rng.randrange(int(hz * 0.8))
        d.point((sx, sy), fill=(255, 255, 255))
    r = int(h * 0.27)
    sun = Image.new("RGB", (2 * r, 2 * r))
    sd = ImageDraw.Draw(sun)
    for y in range(2 * r):
        t = y / (2 * r)
        sd.line([(0, y), (2 * r, y)], fill=(255, int(220 - 160 * t), int(60 + 90 * t)))
    mask = Image.new("L", (2 * r, 2 * r))
    md = ImageDraw.Draw(mask)
    md.ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
    for i in range(7):                         # the bands cut through its lower half
        y = int(r * (1.05 + i * 0.13))
        md.rectangle([0, y, 2 * r, y + 3 + i * 2], fill=0)
    sky.paste(sun, (w // 2 - r, hz - int(r * 1.35)), mask)
    frames = []
    for f in range(n):
        img = sky.copy()
        d = ImageDraw.Draw(img)
        d.rectangle([0, hz, w, h], fill=(14, 2, 30))
        grid = (255, 60, 200)
        for i in range(-24, 25):               # lines to the vanishing point
            d.line([(w / 2 + i * 6, hz), (w / 2 + i * w / 9, h)], fill=grid, width=2)
        for k in range(18):                    # rungs, perspective-spaced, sliding one rung per loop
            z = 1 + k - f / n
            y = hz + (h - hz) * (1.2 / z)
            if hz < y <= h:
                d.line([(0, y), (w, y)], fill=grid, width=2)
        d.line([(0, hz), (w, hz)], fill=(255, 120, 230), width=3)
        frames.append(_bloom(img, 11, 0.85))
    return frames


_MAKERS = {"inferno": _inferno, "plasma": _plasma, "warp": _warp, "money": _money, "synthwave": _synthwave}


# ── the user's own GIFs ──────────────────────────────────────────────────────

def gif_dir():
    d = os.path.join(paths.get_data_dir(), GIF_DIR)
    os.makedirs(d, exist_ok=True)
    return d


def _names():
    """What each GIF was called when it was added -- its file name is only a safe id."""
    import json
    try:
        with open(os.path.join(gif_dir(), "names.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_names(names):
    import json
    with open(os.path.join(gif_dir(), "names.json"), "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, indent=1)


def user_gifs():
    """[(id, name)] for every GIF the user has added, newest first."""
    d = gif_dir()
    files = [f for f in os.listdir(d) if f.lower().endswith(".gif")]
    files.sort(key=lambda f: os.path.getmtime(os.path.join(d, f)), reverse=True)
    names = _names()
    return [(f"gif:{f[:-4]}", names.get(f[:-4]) or f[:-4].replace("-", " ")) for f in files]


def _cover(img, w, h):
    """Scale to fill and centre-crop, so the picture keeps its proportions."""
    scale = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * scale)), max(h, round(img.height * scale))), _lanczos())
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def _moving_box(frames):
    """The part of a GIF that actually moves, as a crop box, or None.

    Meme GIFs come framed -- black borders, a white rule, a caption underneath
    -- and none of that should end up behind the card. Whatever stays still
    across the whole loop is frame; what changes is the video.
    """
    Image, ImageChops, _, ImageFilter = _pil()
    if len(frames) < 3:
        return None
    w, h = frames[0].size
    small = [f.convert("L").resize((max(1, w // 4), max(1, h // 4))) for f in
             frames[:: max(1, len(frames) // 16)]]
    acc = Image.new("L", small[0].size)
    for a, b in zip(small, small[1:]):
        acc = ImageChops.lighter(acc, ImageChops.difference(a, b))
    mask = acc.filter(ImageFilter.MaxFilter(3)).point(lambda v: 255 if v > 24 else 0)
    box = mask.getbbox()
    if not box:
        return None
    l, t, r, b = (v * 4 for v in box)
    inset = max(6, round(0.025 * min(w, h)))                       # clear of the rule round the video
    l, t, r, b = l + inset, t + inset, min(w, r) - inset, min(h, b) - inset
    if (r - l) * (b - t) < 0.3 * w * h or r <= l or b <= t:
        return None
    return (l, t, r, b)


def _gif_frames(path, w, h, n):
    """A GIF's frames on our clock: resampled to n frames of FRAME_MS, the
    loop no longer than its own (capped at n frames' worth)."""
    from PIL import ImageSequence
    Image = _pil()[0]
    src = Image.open(path)
    raw, times = [], []
    t = 0
    for fr in ImageSequence.Iterator(src):
        raw.append(fr.convert("RGB"))
        times.append(t)
        t += max(20, fr.info.get("duration", 100) or 100)
    if not raw:
        raise ValueError("no frames")
    total = t
    box = _moving_box(raw)
    count = max(1, min(n, round(total / FRAME_MS)))
    out = []
    for i in range(count):
        at = i * total / count
        j = max(k for k, s in enumerate(times) if s <= at)
        fr = raw[j].crop(box) if box else raw[j]
        out.append(_cover(fr, w, h))
    return out


def gif_id(name):
    """A filesystem-safe id from whatever the GIF was called."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:40]
    return slug or "gif"


def resolve_gif_url(url):
    """Where the GIF itself lives, for a link to one on Giphy or Tenor or anywhere.

    A Giphy page's id gives its media URL directly. Anything else that isn't
    already a .gif is fetched and its share image read from the page.
    """
    url = (url or "").strip()
    m = re.search(r"giphy\.com/(?:gifs|stickers|clips)/(?:[^/?#]*-)?([A-Za-z0-9]+)(?:[/?#]|$)", url) \
        or re.search(r"media\d*\.giphy\.com/media/(?:v1\.[^/]+/)?([A-Za-z0-9]+)/", url) \
        or re.search(r"i\.giphy\.com/([A-Za-z0-9]+)\.gif", url)
    if m:
        return f"https://media.giphy.com/media/{m.group(1)}/giphy.gif"
    if re.search(r"\.gif(?:$|\?)", url, re.I):
        return url
    from curl_cffi import requests as creq
    page = creq.get(url, timeout=20, impersonate="chrome").text
    for pat in (r'<meta[^>]+(?:property|name)="(?:og:image|og:image:url|twitter:image)"[^>]+content="([^"]+\.gif[^"]*)"',
                r'content="([^"]+\.gif[^"]*)"[^>]+(?:property|name)="(?:og:image|twitter:image)"',
                r'(https://[^"\'\s>]+\.gif)'):
        m = re.search(pat, page, re.I)
        if m:
            return m.group(1).replace("&amp;", "&")
    raise ValueError("couldn't find a GIF at that link")


def download(url):
    """A GIF's bytes, or None. Up to MAX_GIF_BYTES; a browser's fingerprint for picky CDNs."""
    from curl_cffi import requests as creq
    r = creq.get(url, timeout=30, impersonate="chrome")
    if r.status_code >= 400 or len(r.content) > MAX_GIF_BYTES:
        return None
    return r.content


def add_gif(data, name):
    """Keep a GIF the user chose. Returns its background id."""
    Image = _pil()[0]
    if not data or len(data) > MAX_GIF_BYTES:
        raise ValueError("that GIF is empty or over 15 MB")
    img = Image.open(io.BytesIO(data))
    if (img.format or "").upper() != "GIF":
        raise ValueError("that isn't a GIF")
    base = gif_id(name)
    d = gif_dir()
    slug, i = base, 2
    while os.path.exists(os.path.join(d, slug + ".gif")):
        slug, i = f"{base}-{i}", i + 1
    with open(os.path.join(d, slug + ".gif"), "wb") as f:
        f.write(data)
    names = _names()
    names[slug] = (name or "").strip()[:40] or slug
    _save_names(names)
    return f"gif:{slug}"


def remove_gif(bg_id):
    if not (bg_id or "").startswith("gif:"):
        return False
    slug = os.path.basename(bg_id[4:])
    path = os.path.join(gif_dir(), slug + ".gif")
    if os.path.exists(path):
        os.remove(path)
        names = _names()
        if names.pop(slug, None) is not None:
            _save_names(names)
        return True
    return False


# ── one entry point ──────────────────────────────────────────────────────────

_cache = {}


def frames(bg_id, w, h, n=FRAMES):
    """RGB frames for a background id: a built-in name or "gif:<id>".

    Built-ins are cached in memory per size -- they cost a second or two to
    draw and never change. Unknown ids fall back to the first built-in.
    """
    key = (bg_id, w, h, n)
    if key in _cache:
        return _cache[key]
    if (bg_id or "").startswith("gif:"):
        path = os.path.join(gif_dir(), os.path.basename(bg_id[4:]) + ".gif")
        out = _gif_frames(path, w, h, n)
    else:
        out = _MAKERS.get(bg_id, _inferno)(w, h, n)
    if len(_cache) > 12:
        _cache.clear()
    _cache[key] = out
    return out


def choices():
    """Every background the recap can use, built-ins first."""
    return ([{"id": k, "name": v, "kind": "builtin"} for k, v in BUILTIN.items()]
            + [{"id": i, "name": n, "kind": "gif"} for i, n in user_gifs()])
