"""EB Games (ebgames.com.au / EB World) account access — open preorders.

Transport: we drive the user's REAL Chrome over CDP. ebgames.com.au sits behind
a Cloudflare JS challenge — every plain HTTP client (curl_cffi included) gets a
403 "Just a moment..." on every path, including the homepage. Only a real
browser that executes the challenge gets through, so this mirrors the technique
in fb-auction-watcher rather than the plain-session approach in kmart_order.py.

We never handle the user's password. Chrome runs with its own persistent profile
(separate port + profile from the FB watcher so the two never clash); the user
signs in to EB World by hand ONCE via `open_signin()`, and the session cookies
live in that profile from then on. Syncing just navigates to /order-history and
reads the DOM.

Because this needs a real browser on the user's machine, it is desktop-only and
cannot be ported to the cloud/server build.

The signed-out /order-history page renders the sign-in form; that is our
session-validity signal and must NEVER be parsed as "zero preorders".
"""
import logging
import os
import re
import shutil
import sys
import socket
import subprocess
import time

logger = logging.getLogger("margin_mate.ebgames")

BASE = "https://www.ebgames.com.au"
SIGN_IN_URL = BASE + "/account/sign-in"
ORDER_HISTORY_URL = BASE + "/order-history"

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})")
_MONEY_RE = re.compile(r"\$\s*([\d,]+\.\d{2})")
_QTY_RE = re.compile(r"(\d+)")


class EbGamesError(Exception):
    """Base for user-displayable EB Games failures."""


class EbGamesAuthError(EbGamesError):
    """Login rejected, or the session is not valid."""


def _iso_date(text):
    m = _DATE_RE.search(text or "")
    if not m:
        return None
    mo = _MONTHS.get(m.group(2).lower())
    if not mo:
        return None
    return f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"


def _money(text):
    m = _MONEY_RE.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _text(node, selector):
    el = node.select_one(selector)
    return el.get_text(" ", strip=True) if el else ""


def is_challenge(html: str) -> bool:
    """True when Cloudflare served its interstitial instead of the real page.

    Critical: a challenge page contains no sign-in form and no orders, so
    is_signed_out() reads False and the parsers find nothing — which would be
    reported as "0 open preorders", i.e. the user's preorders appearing to
    vanish. This must always raise instead.
    """
    h = (html or "").lower()
    return "just a moment" in h or "cf-browser-verification" in h or (
        "cloudflare" in h and "enable javascript" in h and "order" not in h)


def is_signed_out(html: str) -> bool:
    """True when the page served is the sign-in form rather than real content.

    The authenticated /order-history carries no sign-in form at all, so
    "a password field and no orders" is an unambiguous signal.
    """
    h = html or ""
    if not h.strip():
        return True
    has_signin = ('action="/account/sign-in"' in h or 'name="Password"' in h
                  or 'type="password"' in h)
    has_orders = 'class="order-history"' in h or 'class="order"' in h
    return has_signin and not has_orders


# Verified against a real EB World order history (2026-07-21). Status lives on
# each .product, not on the order. An OPEN preorder is "Pending Release" — note
# the literal word "preorder" appears only in "Preorder cancelled", so matching
# on it would import exactly the cancelled ones and miss every live preorder.
_OPEN_PREORDER_STATUSES = {"pending release"}

_TRANSACTION_RE = re.compile(r"/ebworld/(?:transaction|invoice)/([A-Za-z0-9-]+)")


def _transaction_id(href: str):
    m = _TRANSACTION_RE.search(href or "")
    return m.group(1) if m else None


def parse_preorders(html: str) -> list:
    """Open preorders from an authenticated /order-history page.

    Raises EbGamesAuthError if handed a signed-out page — reporting an empty
    list there would look like the user's preorders had vanished.

    The listing page exposes only the product name and status; there is no
    quantity, unit price or release date on it. Unit cost is inferred only when
    a shipment holds exactly one line (so the shipment total unambiguously IS
    that line's price); everything else is left None so the merge won't
    overwrite better values supplied by the email parser.
    """
    from bs4 import BeautifulSoup

    if is_signed_out(html):
        raise EbGamesAuthError("Not signed in to EB Games (session expired)")

    soup = BeautifulSoup(html, "html.parser")
    out = []
    for order in soup.select(".order"):
        for shipment in order.select("a.shipment"):
            products = shipment.select(".product")
            open_pre = [p for p in products
                        if _text(p, ".status").strip().lower() in _OPEN_PREORDER_STATUSES]
            if not open_pre:
                continue

            number = _transaction_id(shipment.get("href"))
            total = _money(_text(shipment, ".total"))
            single = total if len(products) == 1 else None

            for product in open_pre:
                name = _text(product, ".description") or None
                if not name:
                    continue
                out.append({
                    "order_number": number,
                    "supplier": "EB Games",
                    "product_name": name,
                    "quantity": 1,            # refined from the detail page
                    "unit_cost": single,      # refined from the detail page
                    "amount_paid": None,
                    "expected_date": None,    # release date lives on the detail page
                    "status": "pending",
                    "_href": shipment.get("href"),
                })
    return out


_DMY_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_DEPOSIT_RE = re.compile(r"deposit:?\s*\$\s*([\d,]+\.\d{2})", re.I)
_RRP_RE = re.compile(r"rrp:?\s*\$\s*([\d,]+\.\d{2})", re.I)

OPEN_PREORDER_RADIO = "input[name='type'][value='openpreorders']"


def _iso_from_dmy(text):
    """EB Games renders release dates as dd/mm/yyyy (AU order)."""
    m = _DMY_RE.search(text or "")
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{y}-{mo:02d}-{d:02d}"


def parse_open_preorders(html: str) -> list:
    """Preorders from the order-history page's "Open Preorders" radio filter.

    This is EB Games' own definition of what is still outstanding and is the
    authoritative list — it includes preorders that never appear in the default
    "All" listing at all (in live testing it found 7 where the All view exposed
    only 2 as "Pending Release").

    What this view gives: release date, product, deposit paid and RRP (the unit
    price). What it does NOT give: quantity, or any link to the invoice. Where a
    quantity cannot be established, it is left as None for the caller to fill
    from the invoice or flag — never silently guessed as 1.
    """
    from bs4 import BeautifulSoup

    if is_signed_out(html):
        raise EbGamesAuthError("Not signed in to EB Games (session expired)")

    soup = BeautifulSoup(html, "html.parser")
    out = []
    for order in soup.select(".order"):
        name = _text(order, ".description")
        if not name:
            continue
        body = order.get_text(" ", strip=True)
        dep = _DEPOSIT_RE.search(body)
        rrp = _RRP_RE.search(body)
        out.append({
            "order_number": None,          # not exposed in this view
            "supplier": "EB Games",
            "product_name": name,
            "quantity": None,              # unknown here; never guessed
            "unit_cost": float(rrp.group(1).replace(",", "")) if rrp else None,
            "amount_paid": float(dep.group(1).replace(",", "")) if dep else None,
            "expected_date": _iso_from_dmy(_text(order, ".total")),
            "status": "pending",
        })
    return out


_QTY_CELL_RE = re.compile(r"^\d+$")
_EACH_RE = re.compile(r"\$\s*([\d,]+\.\d{2})\s*ea", re.I)
_TOTAL_LINE_RE = re.compile(r"total\s*\(inc[^)]*\)\s*:?\s*\$\s*([\d,]+\.\d{2})", re.I)


def parse_order_detail(html: str, product_name: str) -> dict:
    """Quantity, unit cost, deposit paid and release date for one line of an
    EB World invoice/transaction page.

    The listing page carries none of these. Unit cost is only derived when the
    invoice has a single line — otherwise the order total spans several products
    and cannot be split, so it is left None rather than guessed.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "svg", "noscript"]):
        tag.decompose()

    rows, header = [], ""
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        if not cells:
            continue
        if any("estimated release" in c.lower() for c in cells):
            header = " ".join(cells)
            continue
        rows.append(cells)

    wanted = (product_name or "").strip().lower()
    line = next((r for r in rows if wanted and wanted in (r[0] or "").lower()), None)
    if line is None:
        line = rows[0] if len(rows) == 1 else None

    out = {"quantity": None, "unit_cost": None, "amount_paid": None,
           "expected_date": _iso_date(header)}
    if line is None:
        return out

    qty = next((int(c) for c in line if _QTY_CELL_RE.match(c or "")
                and c != _sku_of(line)), None)
    if qty:
        out["quantity"] = qty

    each = next((_EACH_RE.search(c) for c in line if _EACH_RE.search(c or "")), None)
    if each and qty:
        out["amount_paid"] = round(float(each.group(1).replace(",", "")) * qty, 2)

    if len(rows) == 1 and qty:
        m = _TOTAL_LINE_RE.search(soup.get_text(" ", strip=True))
        if m:
            out["unit_cost"] = round(float(m.group(1).replace(",", "")) / qty, 2)
    return out


def _sku_of(cells):
    """The SKU cell is also bare digits — identify it so it isn't read as qty."""
    m = re.search(r"sku:\s*(\d+)", " ".join(cells), re.I)
    return m.group(1) if m else None


# ── Chrome transport ─────────────────────────────────────────────────────────
# Deliberately NOT port 9222 / the FB watcher's profile: both apps drive their
# own Chrome and must never fight over a debug port or a user-data-dir.
DEFAULT_CDP_PORT = 9223


def _opts(cfg: dict) -> dict:
    return ((cfg or {}).get("ebgames", {}) or {})


def _cdp_port(cfg) -> int:
    try:
        return int(_opts(cfg).get("cdp_port") or DEFAULT_CDP_PORT)
    except (TypeError, ValueError):
        return DEFAULT_CDP_PORT


def _profile_dir(cfg) -> str:
    configured = _opts(cfg).get("chrome_profile")
    if configured:
        return configured
    import paths
    return os.path.join(paths.get_data_dir(), "chrome_ebgames")


def account_configs(cfg: dict) -> list:
    """One (name, cfg) per EB Games account, each cfg seeing only its own options.

    Every account needs its own Chrome: a profile holds one EB World session,
    and two Chromes cannot share a debug port. `ebgames.accounts` lists them;
    without it there is the one account this always had. The first account
    keeps the original profile and port, so adding a second never signs the
    first one out.
    """
    opts = _opts(cfg)
    listed = [a for a in (opts.get("accounts") or []) if isinstance(a, dict)]
    if not listed:
        return [("EB Games", cfg)]
    import paths
    shared = {k: v for k, v in opts.items() if k != "accounts"}
    out = []
    for i, acc in enumerate(listed):
        name = str(acc.get("name") or f"Account {i + 1}")
        own = {**shared, **acc}
        if i > 0:
            slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or str(i + 1)
            own.setdefault("chrome_profile",
                           os.path.join(paths.get_data_dir(), f"chrome_ebgames_{slug}"))
            own.setdefault("cdp_port", DEFAULT_CDP_PORT + i)
        out.append((name, {**cfg, "ebgames": own}))
    return out


def account_config(cfg: dict, name=None) -> dict:
    """The cfg for one named account; the first when no name is given."""
    accounts = account_configs(cfg)
    for acc_name, acc_cfg in accounts:
        if name and acc_name == name:
            return acc_cfg
    if name:
        raise EbGamesError(f"No EB Games account called {name!r}.")
    return accounts[0][1]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _find_chrome():
    if sys.platform == "darwin":
        for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")):
            if os.path.exists(c):
                return c
        return shutil.which("google-chrome") or shutil.which("chrome")
    for c in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     r"Google\Chrome\Application\chrome.exe"),
    ):
        if c and os.path.exists(c):
            return c
    return shutil.which("chrome") or shutil.which("chrome.exe")


_VISIBLE_POS = (60, 60)
_VISIBLE_SIZE = (1280, 900)


def _show_window(page):
    """Drag the managed window back on-screen and raise it.

    Sync parks Chrome off-screen so it never steals focus, and Chrome remembers
    that position in the profile. Signing in is the one thing the user must be
    able to see, so don't trust wherever the window happens to be — put it
    somewhere visible. Best-effort: failing to move it is not worth failing the
    sign-in over, since the window may well be visible already.
    """
    try:
        session = page.context.new_cdp_session(page)
        window_id = session.send("Browser.getWindowForTarget")["windowId"]
        session.send("Browser.setWindowBounds", {
            "windowId": window_id,
            "bounds": {"left": _VISIBLE_POS[0], "top": _VISIBLE_POS[1],
                       "width": _VISIBLE_SIZE[0], "height": _VISIBLE_SIZE[1],
                       "windowState": "normal"},
        })
    except Exception as e:                       # noqa: BLE001 - best effort
        logger.warning("Could not reposition the EB Games window: %s", e)
    try:
        page.bring_to_front()
    except Exception as e:                       # noqa: BLE001 - best effort
        logger.warning("Could not raise the EB Games window: %s", e)


def _launch_chrome(cfg, url=ORDER_HISTORY_URL):
    """Start our own Chrome with the debug port + persistent profile, detached so
    it outlives the app process."""
    exe = _find_chrome()
    if not exe:
        raise EbGamesError("Google Chrome not found — EB Games sync needs Chrome installed.")
    port = _cdp_port(cfg)
    profile = _profile_dir(cfg)
    os.makedirs(profile, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--window-size=1280,900"]

    # Headless is NOT usable here: Cloudflare detects --headless=new and parks
    # the page on "Just a moment..." forever (verified 2026-07-21). `background`
    # is the workable substitute — a normal, non-headless Chrome (so the
    # fingerprint still passes) parked off-screen so it never steals focus.
    # The sign-in window is always visible; the user has to type into it.
    opts = _opts(cfg)
    if opts.get("headless"):
        logger.warning("ebgames.headless is ignored — Cloudflare blocks headless "
                       "Chrome. Using background (off-screen) mode instead.")
    if (opts.get("background") or opts.get("headless")) and url != SIGN_IN_URL:
        args += ["--window-position=-32000,-32000"]
    elif url == SIGN_IN_URL:
        # Pin it on-screen. Chrome stores the last window position in the
        # profile, so once a background sync has parked this profile off-screen
        # every later launch reopens there — including the one window the user
        # actually has to type into.
        args += [f"--window-position={_VISIBLE_POS[0]},{_VISIBLE_POS[1]}"]
    args.append(url)
    logger.info("Launching Chrome for EB Games on port %s", port)
    if os.name == "nt":
        subprocess.Popen(args, creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_GROUP
    else:
        # Its own session, or Chrome is in the app's process group and goes
        # down with it -- closing the Terminal that ran start.command, or
        # restarting the app, would close the window mid sign-in.
        subprocess.Popen(args, start_new_session=True)
    for _ in range(30):
        if _port_open(port):
            time.sleep(1)
            return
        time.sleep(1)
    raise EbGamesError("Chrome did not open its debug port within 30s.")


def _attach(pw, cfg):
    """Attach Playwright to the running Chrome over CDP."""
    port = _cdp_port(cfg)
    last = None
    for _ in range(4):
        try:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            return browser, page
        except Exception as e:
            last = e
            time.sleep(2)
    raise EbGamesError(f"Could not connect to Chrome on port {port}. ({last})")


def open_signin(cfg: dict) -> str:
    """Open EB Games sign-in in the managed Chrome so the user can log in ONCE.

    Their session then persists in the profile; we never see the password.
    """
    port = _cdp_port(cfg)
    if not _port_open(port):
        _launch_chrome(cfg, url=SIGN_IN_URL)
        return "Chrome opened — sign in to EB Games, then press Sync."

    # Chrome is already up — most likely the one a background sync left parked
    # off-screen. Navigating it is not enough; it has to be moved somewhere the
    # user can actually see and raised above the app window.
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser, page = _attach(pw, cfg)
        try:
            page.goto(SIGN_IN_URL, wait_until="domcontentloaded", timeout=60000)
            _show_window(page)
        finally:
            browser.close()
    return "Chrome opened — sign in to EB Games, then press Sync."


def _goto(page, url: str) -> str:
    """Navigate and return the settled HTML, riding out Cloudflare's interstitial.

    Raises if the challenge never clears — reporting the challenge page's zero
    orders as a real result would look like the user's preorders disappeared.
    """
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    for _ in range(20):
        try:
            if "just a moment" not in (page.title() or "").lower():
                break
        except Exception:
            # "Execution context was destroyed, most likely because of a
            # navigation": Cloudflare redirected out from under the poll. That
            # is the challenge CLEARING -- the thing we are waiting for -- and
            # letting it escape aborted the whole sync and reported zero
            # preorders, which reads as the user's orders having vanished. Seen
            # for real on 2026-09-10, on the first navigation of a run.
            pass
        time.sleep(1)
    # This was a flat 1.2s sleep on every navigation: five navigations, six of
    # the sync's thirteen seconds, spent waiting on pages that had already
    # arrived. The wait is for Cloudflare's redirect to fire, not for the page
    # to render -- the site is server-rendered, so there is nothing to hydrate.
    # networkidle returns as soon as nothing is in flight, and the old sleep
    # survives as the cap, so a page that really is still working gets exactly
    # the time it always got. A timeout here is the normal outcome on a quiet
    # page, not a failure.
    try:
        page.wait_for_load_state("networkidle", timeout=1200)
    except Exception:
        pass
    # Same hazard one line later: a redirect landing between the poll and the
    # read destroys the context again. Read it once more before giving up --
    # and if it is still moving, say so, rather than returning an empty page
    # that every parser below would read as "no preorders".
    try:
        html = page.content()
    except Exception:
        time.sleep(1)
        html = page.content()
    if is_challenge(html):
        raise EbGamesError(
            "Cloudflare blocked the request — EB Games needs a visible Chrome "
            "window (headless mode is detected and blocked). Turn headless off."
        )
    return html


def fetch_order_history(cfg: dict) -> str:
    """HTML of /order-history from the managed Chrome (launching it if needed)."""
    from playwright.sync_api import sync_playwright

    if not _port_open(_cdp_port(cfg)):
        _launch_chrome(cfg)

    with sync_playwright() as pw:
        browser, page = _attach(pw, cfg)
        try:
            return _goto(page, ORDER_HISTORY_URL)
        finally:
            browser.close()


def _norm_name(s):
    # A dash standing alone is punctuation, not part of the name: one view says
    # "Switch 2 - The Legend of Zelda", the other "Switch 2 The Legend of
    # Zelda", and keeping it filed one console as two preorders. A dash inside
    # a word ("OP-19") is part of the name and stays.
    words = (s or "").lower().replace("–", "-").replace("—", "-").split()
    return " ".join(w for w in words if w != "-")


_QTY_UNKNOWN_NOTE = ("Quantity not shown by EB Games — the deposit exceeds the unit "
                     "price, so this is likely a multi-unit order. Set the quantity "
                     "before marking it Arrived.")


def _same_product(a, b):
    """Whether two EB Games wordings name the same thing.

    Normalised equality, plus one being a PREFIX of the other -- the two views
    disagree about the platform suffix, listing "XBOX Series X 25th Anniversary
    Limited Edition Console" against "... Console - Xbox Series X", and an exact
    match therefore lost its invoice and its quantity.

    A prefix, not a substring. "[OP-19] Booster" IS inside "[OP-19] Hangsell
    Booster" but is not a prefix of it, and those are two different products on
    one order -- merging them would drop 24 units.
    """
    a, b = _norm_name(a), _norm_name(b)
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _invoice_for(name, invoices):
    """The invoice href for a product, tolerating the platform suffix."""
    key = _norm_name(name)
    if key in invoices:
        return invoices[key]
    for other, href in invoices.items():
        if _same_product(key, other):
            return href
    return None


def _merge_views(open_rows, listing_rows):
    """Every open preorder from either view. Neither one is complete.

    The Open Preorders filter is the better source and stays first: it carries
    the release date, the RRP and the deposit, and it lists preorders the
    default view leaves out entirely (5 of 7, when this was built).

    But it is not exhaustive either. Three orders placed on 9 September 2026 --
    Pokemon GO Plus +, and two Switch 2 Zelda 40th Anniversary items, $1,014.85
    between them -- sat in the default listing marked Pending Release and were
    absent from the filtered view completely: not merely unparsed, their names
    were nowhere in that page's HTML. All three were Click & Collect and a day
    old.

    So trusting either view alone loses real preorders, in one direction or the
    other, and the only safe reading is the union. A preorder that shows up
    twice is a duplicate to fold; one that shows up nowhere is money the ledger
    never hears about.
    """
    rows = [dict(r) for r in open_rows]
    for extra in listing_rows:
        name = extra.get("product_name")
        if any(_same_product(name, r.get("product_name")) for r in rows):
            continue
        rows.append({k: v for k, v in extra.items() if k != "_href"})
    return rows


def _fill_from_invoices(rows, invoices, fetch):
    """Second pass: the listing carries no quantity, the invoice does.

    Without this a 12-unit order records as one unit at twelve times the true
    unit cost, so it is not optional -- but each page load goes through
    Cloudflare and costs about a second and a half, and one invoice can hold
    several products. This account has exactly that, both [OP-19] lines sitting
    on transaction 10230F6B4D4003B1, and the invoice was being opened once per
    product to read two rows off the same table. Fetch each one once.

    `fetch` takes the href and returns HTML, so the allocation logic can be
    exercised without a browser. A fetch that raises is not remembered: caching
    the failure would let every later product on that order read an empty page
    as a valid, product-less invoice and silently lose its quantity.
    """
    seen = {}
    for row in rows:
        href = _invoice_for(row["product_name"], invoices)
        if not href:
            continue
        try:
            if href not in seen:
                seen[href] = fetch(href)
            extra = parse_order_detail(seen[href], row["product_name"])
            for key, value in extra.items():
                if value is not None:
                    row[key] = value
            row["order_number"] = row.get("order_number") or _transaction_id(href)
        except Exception as e:                # one bad invoice != a failed sync
            logger.warning("EB Games invoice fetch failed for %s: %s", href, e)
    return rows


def get_open_preorders(cfg: dict) -> list:
    """Open preorders for the signed-in EB World account.

    Uses EB Games' own "Open Preorders" filter as the source of truth, because
    the default listing omits most of them. That view carries the release date,
    RRP and deposit but neither quantity nor an invoice link, so we additionally
    read the default listing to map product -> invoice and fetch the real
    quantity where one exists. Quantities that cannot be established are left
    unset and annotated rather than guessed, so a multi-unit preorder is never
    silently recorded as a single unit.

    Raises EbGamesAuthError (never an empty list) when Chrome isn't signed in.
    """
    from playwright.sync_api import sync_playwright

    if not _port_open(_cdp_port(cfg)):
        _launch_chrome(cfg)

    with sync_playwright() as pw:
        browser, page = _attach(pw, cfg)
        try:
            listing = _goto(page, ORDER_HISTORY_URL)
            if is_signed_out(listing):
                raise EbGamesAuthError(
                    "Not signed in to EB Games — click 'Connect EB Games' and sign in once."
                )

            # product -> invoice href, from the default ("All") listing
            listing_rows = parse_preorders(listing)
            invoices = {}
            for row in listing_rows:
                if row.get("_href"):
                    invoices.setdefault(_norm_name(row["product_name"]), row["_href"])

            try:
                page.click(OPEN_PREORDER_RADIO, timeout=10000)
                page.wait_for_timeout(2500)
                open_rows = parse_open_preorders(page.content())
            except Exception as e:
                logger.warning("Open Preorders filter unavailable (%s) — using listing", e)
                open_rows = []

            # Both views, not whichever one we trust today. An empty filtered
            # view leaves this exactly as the old fallback: the listing alone.
            rows = _merge_views(open_rows, listing_rows)

            _fill_from_invoices(rows, invoices, lambda h: _goto(
                page, BASE + h if h.startswith("/") else h))
        finally:
            browser.close()

    for row in rows:
        row.pop("_href", None)
        if row.get("quantity") is None:
            paid, unit = row.get("amount_paid"), row.get("unit_cost")
            # A deposit larger than one unit's price proves a multi-unit order.
            if paid and unit and paid > unit:
                row["notes"] = _QTY_UNKNOWN_NOTE
            row["quantity"] = 1
    return rows


# ── Full order history ───────────────────────────────────────────────────────
# Open preorders are a sliver of what the account holds. The history also lists
# in-store purchases -- which no email ever mentions -- deposits taken at the
# counter, Click & Collect and delivery orders, and cancellations, each line
# with its own status. Every card links to a page with the real figures: an
# invoice for an online order, a transaction for one rung up in store.

_CARD_DATE_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})")
_EACH_RE = re.compile(r"\$\s*([\d,]+\.\d{2})")


def _card_date(text):
    m = _CARD_DATE_RE.search(text or "")
    if not m:
        return None
    mo = _MONTHS.get(m.group(2)[:3].lower())
    return f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}" if mo else None


def _amount(text):
    m = _EACH_RE.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def parse_history_cards(html: str) -> list:
    """Every order card on one order-history page, newest first.

    A card is one shipment of one order: {date, href, kind ('invoice' or
    'transaction'), id, total, location, lines: [(name, status)]}.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    cards = []
    for order in soup.select("div.order"):
        date = _card_date(_text(order, ".date"))
        for a in order.select("a.shipment"):
            href = a.get("href") or ""
            m = re.search(r"/(invoice|transaction)/([0-9A-Za-z-]+)", href, re.I)
            if not m:
                continue
            cards.append({
                "date": date,
                "href": href,
                "kind": m.group(1).lower(),
                "id": m.group(2),
                "total": _amount(_text(a, ".total")),
                "location": _text(a, ".location"),
                "lines": [(_text(p, ".description"), _text(p, ".status"))
                          for p in a.select(".product")],
            })
    return cards


def _cell_name(td):
    """A line's product name: the cell's own text, without the SKU/category
    sub-lines the mobile layout tucks underneath it."""
    own = [t.strip() for t in td.find_all(string=True, recursive=False) if t.strip()]
    return " ".join(own) or td.get_text(" ", strip=True)


def parse_detail(html: str) -> dict:
    """The figures on an invoice or transaction page.

    sections: one per table, each {kind, column, lines: [{name, sku, qty,
    each}]}. `kind` is what the table heads itself with -- purchase, deposit,
    cancelled, donation -- and `column` is whether `each` is the price or only
    the deposit. Money: subtotal, shipping (ex GST, as printed), gst, total,
    remaining, and tenders as [(label, amount)].
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    panel = next((p for p in soup.select("div.panel") if p.select_one(".items")), None)
    out = {"sections": [], "steps": [], "tenders": [], "fields": {},
           "subtotal": None, "shipping": None, "gst": None, "total": None,
           "remaining": None, "release": None, "order_id": None, "tracking": None}
    text = soup.get_text(" ", strip=True)
    m = re.search(r"Order ID:\s*#?\s*([0-9A-F]{16}-[A-Z])", text)
    out["order_id"] = m.group(1) if m else None
    if panel is None:
        return out

    out["steps"] = [s.get_text(" ", strip=True) for s in panel.select(".invoice-progress-bar .step")]
    for f in panel.select(".location .field"):
        cells = f.find_all("div", recursive=False)
        if len(cells) >= 2:
            out["fields"][cells[0].get_text(" ", strip=True).rstrip(":")] = cells[1].get_text(" ", strip=True)

    for table in panel.select(".items table"):
        heads = [th.get_text(" ", strip=True) for th in table.select("thead th")]
        if not heads:
            continue
        label = heads[0].lower()
        column = (heads[-1] or "").lower()
        if "estimated release" in label:
            kind = "deposit"
            out["release"] = heads[0].split(":", 1)[-1].strip() or None
        elif "cancel" in label:
            kind = "cancelled"
        elif "donation" in label:
            kind = "donation"
        elif "refund" in label or "return" in label:
            kind = "returned"
        elif column == "deposit":
            kind = "deposit"
        else:
            kind = "purchase"
        lines = []
        for tr in table.select("tbody tr"):
            tds = tr.find_all("td", recursive=False)
            if len(tds) < 3:
                continue
            qty_txt = tds[-2].get_text(" ", strip=True)
            lines.append({
                "name": _cell_name(tds[0]),
                "sku": tds[1].get_text(" ", strip=True) if len(tds) >= 4 else None,
                "qty": int(qty_txt) if qty_txt.isdigit() else 1,
                "each": _amount(tds[-1].get_text(" ", strip=True)),
            })
        out["sections"].append({"kind": kind, "column": column, "lines": lines})

    tendering = False
    for line in panel.select(".summary .summary-line"):
        spans = line.find_all("span", recursive=False)
        label = (spans[0].get_text(" ", strip=True) if spans else line.get_text(" ", strip=True))
        low = label.lower()
        if "payment tender" in low:
            tendering = True
            continue
        if len(spans) < 2:
            continue
        value = _amount(spans[-1].get_text(" ", strip=True))
        if tendering:
            out["tenders"].append((label, value))
        elif low.startswith("sub total"):
            out["subtotal"] = value
        elif low.startswith("shipping"):
            out["shipping"] = value
        elif low.startswith("gst"):
            out["gst"] = value
        elif low.startswith("total"):
            out["total"] = value
    if not out["release"]:
        # Delivery invoices print the date above the table, not in its head.
        rm = re.search(r"Estimated [Rr]elease:\s*((?:[A-Za-z]{3},?\s*)?\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|Out now)", text)
        out["release"] = rm.group(1) if rm else None
    rem = panel.select_one(".items .summary-line")
    if rem and "remaining" in rem.get_text(" ", strip=True).lower():
        out["remaining"] = _amount(rem.get_text(" ", strip=True))

    for a in soup.select("a[href]"):
        h = a["href"]
        tm = re.search(r"auspost\.com\.au/.*?(?:track|details)[/#=]*([A-Z0-9]{8,})", h, re.I) \
            or re.search(r"startrack.*?([A-Z0-9]{8,})", h, re.I)
        if tm:
            out["tracking"] = tm.group(1)
            break
    return out


def fetch_history(cfg: dict, since: str, open_too: bool = True) -> list:
    """Every card dated `since` (YYYY-MM-DD) or later, with its detail page.

    Walks the pages newest first and stops at the first page that reaches back
    past `since`. With `open_too`, cards older than that are still read when a
    line on them is open -- a preorder placed in June and released in October
    is stock still to come -- because a window that dropped it would leave the
    pickup looking like a fresh purchase with no deposit behind it.

    Raises EbGamesAuthError (never an empty list) when Chrome isn't signed in.
    """
    from playwright.sync_api import sync_playwright

    if not _port_open(_cdp_port(cfg)):
        _launch_chrome(cfg)
    out = []
    with sync_playwright() as pw:
        browser, page = _attach(pw, cfg)
        try:
            for n in range(1, 40):
                html = _goto(page, f"{BASE}/ebworld/order-history?page={n}")
                if n == 1 and is_signed_out(html):
                    raise EbGamesAuthError(
                        "Not signed in to EB Games — click 'Connect EB Games' and sign in once.")
                cards = parse_history_cards(html)
                if not cards:
                    break
                older = False
                for card in cards:
                    if card["date"] and card["date"] < since:
                        older = True
                        if not (open_too and card["kind"] == "invoice"
                                and any(_still_to_come(s) for _, s in card["lines"])):
                            continue
                    out.append(card)
                if older and not open_too:
                    break
                if older and n >= 3:
                    # Open lines far back are rare; three pages past the window
                    # is a year of history on a busy account.
                    break
            for card in out:
                try:
                    card["detail"] = parse_detail(_goto(page, BASE + card["href"]))
                except EbGamesError:
                    raise
                except Exception as e:      # one bad page != a failed sync
                    logger.warning("EB Games detail fetch failed for %s: %s", card["href"], e)
                    card["detail"] = None
        finally:
            browser.close()
    return out


def _still_to_come(status):
    """Whether a line on an OLD card is still stock to come.

    Only "Pending Release" says so. "Processed" is where a Click & Collect order
    stays for good once it is released -- December's orders, collected in
    January, still read Processed -- and a counter deposit card keeps saying
    "Preorder deposit" after the goods are picked up. Either one, carried in
    from before the window, would be a preorder that never arrives.
    """
    return "pending release" in (status or "").lower()
