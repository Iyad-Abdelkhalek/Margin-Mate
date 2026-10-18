"""
Email parser — connects to IMAP, fetches merchant order emails,
extracts order data and writes to the database.
"""
import hashlib
import imaplib
import email
import logging
import re
import ssl
from email.header import decode_header
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote
from bs4 import BeautifulSoup
import database
import retailer_parsers as rp

logger = logging.getLogger("margin_mate.email_parser")


def _to_base_currency(order: dict, cfg=None) -> dict:
    """Convert a foreign-currency order into the user's base currency using the
    rate on the order date. Never raises — a failed lookup leaves the order in
    its own currency rather than losing it or valuing it wrongly."""
    try:
        import currency_convert
        return currency_convert.convert_order(database, order, cfg=cfg)
    except Exception as e:
        logger.warning("currency conversion skipped: %s", e)
        return order

# ── Carrier detection ─────────────────────────────────────────────────────────

CARRIER_KEYWORDS = {
    "australia post": ("Australia Post",  "https://auspost.com.au/mypost/track/#/details/{}"),
    "auspost":        ("Australia Post",  "https://auspost.com.au/mypost/track/#/details/{}"),
    "startrack":      ("StarTrack",       "https://startrack.com.au/track-and-trace/?ref={}"),
    "couriers please":("Couriers Please", "https://couriersplease.com.au/Track/Summary?consignmentNumber={}"),
    "dhl":            ("DHL",             "https://www.dhl.com/au-en/home/tracking.html?tracking-id={}"),
    "fedex":          ("FedEx",           "https://www.fedex.com/apps/fedextrack/?tracknumbers={}"),
    "ups":            ("UPS",             "https://www.ups.com/track?tracknum={}"),
    "amazon logistics":("Amazon Logistics","https://track.amazon.com.au/tracking/{}"),
    "sendle":         ("Sendle",          "https://track.sendle.com/tracking?ref={}"),
    "fastway":        ("Aramex/Fastway",  "https://www.aramex.com.au/tools/track?l={}"),
    "aramex":         ("Aramex/Fastway",  "https://www.aramex.com.au/tools/track?l={}"),
    "tnt":            ("TNT",             "https://www.tnt.com/express/en_au/site/shipping-tools/tracking.html?searchType=CON&cons={}"),
    "toll":           ("Toll",            "https://www.tollgroup.com/tools/tracking?ref={}"),
    "hunter express": ("Hunter Express",  "https://www.hunterexpress.com.au/track?ref={}"),
    "gopeople":       ("GoPeople",        "https://www.gopeople.com.au/tracking/?code={}"),
    "go people":      ("GoPeople",        "https://www.gopeople.com.au/tracking/?code={}"),
}

# (pattern, carrier, url_template) — order matters, more specific first
CARRIER_TRACK_PATTERNS = [
    (r"\bTBA\d{12,17}\b",          "Amazon Logistics", "https://track.amazon.com.au/tracking/{}"),
    (r"\bJD\d{18}\b",              "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),
    (r"\b[A-Z]{2}\d{9}AU\b",      "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),
    (r"\bGPM[A-Z0-9]{5,}\b",      "GoPeople",         "https://www.gopeople.com.au/tracking/?code={}"),
    (r"\bST[0-9A-Z]{6,}\b",       "StarTrack",        "https://startrack.com.au/track-and-trace/?ref={}"),
    (r"\b1Z[0-9A-Z]{16}\b",       "UPS",              "https://www.ups.com/track?tracknum={}"),
    (r"\bCP\d{8,12}\b",           "Couriers Please",  "https://couriersplease.com.au/Track/Summary?consignmentNumber={}"),
    (r"\b\d{16,22}\b",             "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),
]

# Tracking URL host → (regex to extract id from href, carrier, canonical url_template)
_TRACKING_URL_PATTERNS = [
    (r"gopeople\.com\.au",         r"code=([A-Z0-9]+)",                  "GoPeople",          "https://www.gopeople.com.au/tracking/?code={}"),
    (r"auspost\.com\.au",          r"[/#]([A-Z0-9]{10,25})(?:[/?&]|$)", "Australia Post",    "https://auspost.com.au/mypost/track/#/details/{}"),
    (r"startrack\.com\.au",        r"ref=([A-Z0-9]{6,})",               "StarTrack",         "https://startrack.com.au/track-and-trace/?ref={}"),
    (r"couriersplease\.com\.au",   r"consignmentNumber=([A-Z0-9]{6,})", "Couriers Please",   "https://couriersplease.com.au/Track/Summary?consignmentNumber={}"),
    (r"track\.amazon\.com",        r"/tracking/([A-Z0-9]{10,20})",      "Amazon Logistics",  "https://track.amazon.com.au/tracking/{}"),
    (r"fedex\.com",                r"tracknumbers=([A-Z0-9]{10,})",     "FedEx",             "https://www.fedex.com/apps/fedextrack/?tracknumbers={}"),
    (r"dhl\.com",                  r"tracking-id=([A-Z0-9]{8,})",       "DHL",               "https://www.dhl.com/au-en/home/tracking.html?tracking-id={}"),
    (r"ups\.com",                  r"tracknum=([A-Z0-9]{10,})",         "UPS",               "https://www.ups.com/track?tracknum={}"),
    (r"sendle\.com",               r"ref=([A-Z0-9]{6,})",               "Sendle",            "https://track.sendle.com/tracking?ref={}"),
    (r"aramex\.com\.au",           r"l=([A-Z0-9]{6,})",                 "Aramex/Fastway",    "https://www.aramex.com.au/tools/track?l={}"),
    (r"hunterexpress\.com\.au",    r"ref=([A-Z0-9]{6,})",               "Hunter Express",    "https://www.hunterexpress.com.au/track?ref={}"),
    (r"tnt\.com",                  r"cons=([A-Z0-9]{6,})",              "TNT",               "https://www.tnt.com/express/en_au/site/shipping-tools/tracking.html?searchType=CON&cons={}"),
]

# Generic label → tracking number pattern (used on plain text body)
_TRACKING_LABEL_RE = re.compile(
    r"(?:tracking\s*(?:id|number|no|code|#)|consignment\s*(?:number|no))[:\s#]*([A-Z0-9]{6,})",
    re.IGNORECASE,
)


def detect_carrier_from_text(text):
    """Return (carrier_name, url_template) from keyword scan, or (None, None)."""
    tl = text.lower()
    for kw, (name, url) in CARRIER_KEYWORDS.items():
        if kw in tl:
            return name, url
    return None, None


def find_tracking_in_text(text):
    """Return (tracking_number, carrier, url_template) or (None, None, None)."""
    # First try labelled patterns (e.g. "Tracking ID: GPM00000003")
    m = _TRACKING_LABEL_RE.search(text)
    if m:
        candidate = m.group(1)
        # Match candidate against each known carrier pattern
        for pattern, carrier, url_tpl in CARRIER_TRACK_PATTERNS:
            if re.search(pattern, candidate):
                return candidate, carrier, url_tpl.format(candidate)
        # Unknown carrier — still return the number, carrier resolved later
        return candidate, None, None

    # Fall back to bare pattern scan
    for pattern, carrier, url_tpl in CARRIER_TRACK_PATTERNS:
        hit = re.search(pattern, text)
        if hit:
            return hit.group(0), carrier, url_tpl.format(hit.group(0))
    return None, None, None


def find_tracking_in_html(html):
    """Extract tracking number + carrier from anchor href URLs in HTML email.
    Handles redirect/click-tracking URLs by URL-decoding the href."""
    if not html:
        return None, None, None
    soup = BeautifulSoup(html, "lxml")
    for a in soup.find_all("a", href=True):
        raw_href = str(a["href"])
        # Check both the raw href and URL-decoded version (catches redirect links)
        for href in dict.fromkeys([raw_href, unquote(raw_href)]):
            for host_pat, id_pat, carrier, url_tpl in _TRACKING_URL_PATTERNS:
                if re.search(host_pat, href, re.IGNORECASE):
                    hit = re.search(id_pat, href, re.IGNORECASE)
                    if hit:
                        tracking = hit.group(1)
                        return tracking, carrier, url_tpl.format(tracking)
        # Also check if the visible link text itself is a tracking number
        link_text = a.get_text(strip=True)
        if link_text:
            tn, carrier, url = find_tracking_in_text(link_text)
            if tn:
                return tn, carrier, url
    return None, None, None


# ── Email utilities ───────────────────────────────────────────────────────────

def decode_str(s):
    if not s:
        return ""
    parts = decode_header(s)
    result = []
    for part, enc in parts:
        if isinstance(part, bytes):
            result.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            result.append(str(part))
    return "".join(result)


def get_email_body(msg):
    """Return (plain_text, html_text) from a Message object."""
    plain, html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            ct = part.get_content_type()
            cd = str(part.get("Content-Disposition", ""))
            if "attachment" in cd:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ct == "text/plain" and not plain:
                plain = decoded
            elif ct == "text/html" and not html:
                html = decoded
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html = decoded
            else:
                plain = decoded
    return plain, html


def html_to_text(html):
    soup = BeautifulSoup(html, "lxml")
    return soup.get_text(separator="\n")


def parse_email_date(date_str):
    """Parse the email Date header and return YYYY-MM-DD, falling back to today."""
    if date_str:
        try:
            return parsedate_to_datetime(date_str).date().isoformat()
        except Exception:
            pass
    return datetime.now(timezone.utc).date().isoformat()


# Generic order-number patterns tried in order (most specific first)
_ORDER_NUM_PATTERNS = [
    re.compile(r"\b(\d{3}-\d{7}-\d{7})\b"),                                          # Amazon
    re.compile(r"(?:order|#)\s*(?:number|no\.?|id|ref(?:erence)?)?[:\s#]*(\d{7,})", re.IGNORECASE),  # long numeric
    re.compile(r"(?:order\s*(?:number|no\.?|id|reference|#)[:\s#]+)([A-Z0-9][A-Z0-9\-]{3,})", re.IGNORECASE),
    re.compile(r"#([A-Z0-9]{4,})\b"),
]

def generic_order_number(subject, text):
    """Try each pattern against subject then body; return first match."""
    for pat in _ORDER_NUM_PATTERNS:
        for src in (subject, text):
            m = pat.search(src)
            if m:
                return m.group(1)
    return None


# Patterns that mark the END of a product name (everything after gets stripped)
_SUFFIX_CUTOFF = re.compile(
    r"\s*[\*\|]\s*(?:item\s*code|sku|unit\s*price|price|qty|quantity|ref)[:\s].*$"
    r"|(?:\s+item\s*code\s*[:\-#])"
    r"|\s+sku\s*[:\-#]"
    r"|\s+unit\s*price\s*[:\-]"
    r"|\s*\$[\d,]+\.\d{2}.*$"
    r"|\s{2,}.*(?:code|sku|price|qty).*$",
    re.IGNORECASE,
)


def _clean_description(raw: str) -> str:
    """Strip item-code / price / qty suffixes that get bundled into the product name."""
    if not raw:
        return raw
    # Step 1: take only the first meaningful line
    first = raw
    for line in raw.splitlines():
        line = line.strip()
        if len(line) >= 5:
            first = line
            break
    # Step 2: truncate at suffix noise on that single line
    cleaned = _SUFFIX_CUTOFF.sub("", first).rstrip("* ").strip()
    return (cleaned or first)[:200]


# Words/phrases that indicate a cell is a label row, not a product name
_NOISE_RE = re.compile(
    r"^(order(\s*(number|#|no|id|ref))?|ship(ping)?|deliver(y|ing)?|dispatch|"
    r"subtotal|sub.total|grand\s*total|order\s*total|total|tax|gst|"
    r"qty|quantity|price|amount|unit\s*price|date|status|payment|"
    r"hello|dear|hi\s|thanks|thank\s*you|congratul|"
    r"you\s+(have|ordered|placed)|we\s+(have|received|will)|"
    r"your\s+(order|account|invoice|receipt)|"
    r"item\s*#?$|description$|product\s*#?$|sku$|"
    r"view\s|track\s|manage\s|visit\s|click\s|shop\s|browse\s|"
    r"sign\s*in|log\s*in|contact|follow\s*us|unsubscrib|privacy|terms|"
    r"©|\$\s*[\d,])",
    re.IGNORECASE,
)


def _is_candidate(t):
    """Return True if text string looks like a product name."""
    t = re.sub(r"\s+", " ", t).strip()
    if not (10 < len(t) < 200):
        return False
    if "http" in t or "@" in t:
        return False
    if re.match(r"^[\$\d]", t):   # starts with price or pure number
        return False
    if re.match(r"^\d+$", t):     # pure number = qty
        return False
    if _NOISE_RE.match(t):
        return False
    return True


def extract_item_description(html, text):
    """Try to pull a product/item name from the email body."""

    if html:
        soup = BeautifulSoup(html, "lxml")
        # Strip noise elements
        for tag in soup(["nav", "footer", "style", "script", "head", "img"]):
            tag.decompose()

        # Strategy 1: well-known CSS class / id names
        CLASS_HINTS = re.compile(
            r"product.?name|item.?name|product.?title|item.?title|"
            r"order.?item|line.?item|product.?desc|item.?desc",
            re.IGNORECASE,
        )
        for tag in soup.find_all(True):
            cls = " ".join(tag.get("class") or [])
            tid = str(tag.get("id") or "")
            if CLASS_HINTS.search(cls) or CLASS_HINTS.search(tid):
                t = re.sub(r"\s+", " ", tag.get_text(" ", strip=True))
                if _is_candidate(t):
                    return _clean_description(t)

        # Strategy 2: table rows that contain a price cell → sibling text cell
        # is the product name (works for Target, Kmart, BigW, Amazon, Shopify)
        for row in soup.find_all("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            cell_texts = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in cells]
            # Row must have at least one price-looking cell
            if not any(re.search(r"\$[\d,]+\.?\d*", ct) for ct in cell_texts):
                continue
            # Find the non-price text cell — that's the product name
            for ct in cell_texts:
                if _is_candidate(ct):
                    return _clean_description(ct)

        # Strategy 3: broad sweep of all leaf-ish tags
        for tag in soup.find_all(["td", "p", "li", "span", "h2", "h3", "h4"]):
            # Skip if has many block children (container, not leaf)
            if tag.find(["table", "ul", "ol", "div"]):
                continue
            ct = re.sub(r"\s+", " ", tag.get_text(" ", strip=True))
            if _is_candidate(ct):
                return _clean_description(ct)

    # Plain-text fallbacks
    for pattern in [
        r"(?:You ordered|Your items?|Items?\s+ordered?|Products?\s+ordered?)[:\s]*([^\n\$]{10,120})",
        r"(?:Description|Item)[:\s]+([A-Z][^\n\$]{10,120})",
        r"(?:^\s*|\n\s*)(\d+\s*[xX×]\s*)([A-Z][^\n\$]{10,120})",
        r"\n([A-Z][a-z][\w ,\-']{10,100})\n",  # Title Case line
    ]:
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if m:
            candidate = m.group(m.lastindex or 1).strip()
            if _is_candidate(candidate):
                return _clean_description(candidate)

    return None


def find_amount(text):
    patterns = [
        r"(?:order total|total amount|grand total|total charged|amount)[:\s]*\$?([\d,]+\.\d{2})",
        r"\$\s*([\d,]+\.\d{2})",
        r"AUD\s*([\d,]+\.?\d*)",
    ]
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                pass
    return None


# ── Pre-order email parser ────────────────────────────────────────────────────

_MONTHS = {"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,
           "jul":7,"aug":8,"sep":9,"oct":10,"nov":11,"dec":12}

def _parse_date_str(s: str):
    """Try to parse a date string into YYYY-MM-DD, return None on failure."""
    s = s.strip().rstrip(".,")
    # ISO: 2025-01-15
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    # DD/MM/YYYY or MM/DD/YYYY (assume DD/MM for AU)
    m = re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        y = int(y) + (2000 if len(y) == 2 else 0)
        return f"{y}-{mo:02d}-{d:02d}"
    # "15 Jan 2025" / "January 15, 2025" / "15th Jan 2025"
    m = re.match(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9}),?\s+(\d{4})", s)
    if m:
        mon = _MONTHS.get(m.group(2)[:3].lower())
        if mon:
            return f"{m.group(3)}-{mon:02d}-{int(m.group(1)):02d}"
    m = re.match(r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})", s)
    if m:
        mon = _MONTHS.get(m.group(1)[:3].lower())
        if mon:
            return f"{m.group(3)}-{mon:02d}-{int(m.group(2)):02d}"
    return None

_QTY_RE = re.compile(
    r"(?:qty|quantity|units?|pcs?\.?|pieces?)[:\s×x*]+(\d+)"
    r"|(\d+)\s*(?:units?|pcs?\.?|pieces?)\b",
    re.IGNORECASE,
)

_SUPPLIER_RE = re.compile(
    r"(?:from|seller|supplier|vendor|company|sold\s+by)[:\s]+([A-Z][A-Za-z0-9 &',.\-]{2,50}?)(?:\s*[<\n]|$)",
    re.IGNORECASE | re.MULTILINE,
)

_ETA_RE = re.compile(
    r"(?:eta|estimated\s+(?:arrival|delivery)|expected\s+(?:arrival|delivery|date)|"
    r"arrival\s+date|deliver(?:y|ed)\s+by|ships?\s+(?:by|on)|dispatch(?:ed)?\s+(?:by|on))"
    r"[:\s]+(\d{1,4}[/\-]\d{1,2}(?:[/\-]\d{2,4})?|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9},?\s+\d{4}|"
    r"[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|"
    r"\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def parse_email_for_preorder(text: str, html: str = "") -> dict:
    """Extract pre-order fields from pasted email text/HTML."""
    result = {}

    # Order number
    order_num = generic_order_number("", text)
    if order_num:
        result["order_number"] = order_num

    # Product name
    desc = extract_item_description(html, text)
    if desc:
        result["product_name"] = desc

    # Amount / unit cost
    amount = find_amount(text)
    if amount:
        result["unit_cost"] = amount

    # Quantity
    m = _QTY_RE.search(text)
    if m:
        result["quantity"] = int(m.group(1) or m.group(2))

    # Supplier name
    m = _SUPPLIER_RE.search(text)
    if m:
        candidate = m.group(1).strip()
        # Filter out obvious noise (email addresses, single words that are labels)
        if " " in candidate or len(candidate) > 4:
            result["supplier"] = candidate

    # Expected arrival / ETA
    m = _ETA_RE.search(text)
    if m:
        parsed = _parse_date_str(m.group(1))
        if parsed:
            result["expected_date"] = parsed

    return result


def scan_emails_for_preorders(config, from_date_str: str, to_date_str: str, keyword: str = ""):
    """Connect to all configured IMAP accounts and scan a date range for purchase order emails."""
    imap_cfg = config.get("imap", {})
    accounts = _get_imap_accounts(imap_cfg)
    if not accounts:
        raise ValueError("No email accounts configured — go to Settings")

    since_d = datetime.strptime(from_date_str, "%Y-%m-%d")
    until_d = datetime.strptime(to_date_str,   "%Y-%m-%d") + timedelta(days=1)
    since  = since_d.strftime("%d-%b-%Y")
    before = until_d.strftime("%d-%b-%Y")

    criteria = f"SINCE {since} BEFORE {before}"
    if keyword:
        safe_kw = keyword.replace('"', "").strip()
        criteria += f' SUBJECT "{safe_kw}"'

    all_results = []
    for account in accounts:
        host     = account.get("host", "imap.gmail.com")
        port     = int(account.get("port", 993))
        username = account.get("username", "")
        password = account.get("password", "")

        ctx  = ssl.create_default_context()
        mail = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
        mail.login(username, password)
        mail.select("INBOX", readonly=True)

        _, data = mail.search(None, f"({criteria})")
        uids = data[0].split() if data and data[0] else []
        uids = uids[-150:][::-1]

        for uid in uids:
            try:
                _, msg_data = mail.fetch(uid, "(RFC822)")
                if not msg_data or not msg_data[0]:
                    continue
                msg      = email.message_from_bytes(msg_data[0][1])
                subject  = decode_str(msg.get("Subject", ""))
                from_hdr = msg.get("From", "")
                date_hdr = msg.get("Date", "")

                plain, html = get_email_body(msg)
                body_text = html_to_text(html) if html else plain

                extracted = parse_email_for_preorder(body_text, html)

                if not extracted.get("order_number") and not extracted.get("product_name"):
                    continue

                if not extracted.get("supplier") and from_hdr:
                    m = re.match(r'^"?([^"<@\n]{2,50})"?\s*<', from_hdr)
                    if m:
                        extracted["supplier"] = m.group(1).strip().strip('"')

                extracted["_subject"]  = subject
                extracted["_from"]     = from_hdr
                extracted["_date"]     = parse_email_date(date_hdr)
                extracted["_account"]  = username
                all_results.append(extracted)
            except Exception:
                continue

        mail.close()
        mail.logout()

    return all_results


# ── Merchant parsers ──────────────────────────────────────────────────────────


def _repair_truncated_kmart_names(msg, order_number, database_mod=None):
    """Re-resolve Kmart line-item names that are still at the email's 50-char cut.

    Runs on Kmart emails that carry no line items of their own. Does nothing --
    and makes no network call -- unless the order actually has a stored name
    sitting at the truncation length, so a delivery email for a healthy order
    costs one indexed query.

    Tempering what this can achieve, verified live 2026-09-02 against the
    signed-in account: Kmart's 50-character cut is in its OWN order record, not
    just the email template. getOrderByHash returns the identical 49-character
    name behind the login. So when the order finally ships this usually finds
    the same truncated string and correctly changes nothing. It is kept because
    it costs one query, it is the right shape if Kmart ever returns a fuller
    name, and it cannot make anything worse -- it only writes a name that
    differs from the stored one. The reliable fix for a name already cut off is
    database.apply_product_names(), supplied by hand.
    """
    import kmart_order
    db = database_mod or database
    pending = db.order_items_needing_names(order_number)
    if not pending:
        return 0

    _, html = get_email_body(msg)
    order = kmart_order.fetch_order_by_hash(kmart_order.extract_order_hash(html))
    if not order or not order.get("items"):
        return 0                      # not shipped yet -- names still not exposed

    by_sku = {str(i["sku"]): i["name"] for i in order["items"] if i.get("sku") and i.get("name")}
    fixed = 0
    for row in pending:
        full = by_sku.get(str(row["sku"]))
        if full and full != row["name"]:
            if db.set_order_item_name(row["id"], full):
                fixed += 1
                try:
                    db.cache_product("Kmart", str(row["sku"]), full)
                except Exception:     # noqa: BLE001 -- cache is best-effort
                    pass
    if fixed:
        logger.info("kmart: repaired %d truncated product name(s) on order %s",
                    fixed, order_number)
    return fixed


def _looks_like_an_order(rec) -> bool:
    """Whether a parsed record is an order at all, rather than a newsletter.

    Parsers are chosen by SENDER, so the one that reads BIG W receipts is handed
    every catalogue BIG W sends too. Those parse "successfully" — a status falls
    out of the subject line — and then arrive carrying nothing: 265 copies of
    "Deals? We've got a catalogue full" in the fetcher, each asking to be
    reviewed by hand, and a parse-failure log that was 192 rows of marketing
    across five retailers.

    An order has at least one of the three things that make it one: a number, a
    line item, or a total. A message with none of them is not a parse that
    failed. It is not an order.
    """
    # A courier's notice is the fourth: it names only the parcel, and the
    # importer finds the order by its tracking number.
    return bool(rec.order_number or rec.items or rec.total or getattr(rec, "tracking_number", None))


def _sender_search_terms(merchant_cfg) -> list:
    """Every FROM substring worth searching for one merchant.

    A relayed mailbox carries the retailer's domain with underscores instead of
    dots, so the configured pattern matches nothing. Deduped and order-stable so
    the same message is not fetched twice when both spellings are present.
    """
    from retailer_parsers import sender_variants

    out, seen = [], set()
    for pattern in merchant_cfg.get("sender_patterns", []):
        for term in sender_variants(pattern):
            if term not in seen:
                seen.add(term)
                out.append(term)
    return out


def _email_timestamp(date_hdr):
    try:
        return parsedate_to_datetime(date_hdr).astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _order_address(msg):
    """The address the retailer wrote to: the one the order was placed with.

    A Hide My Email relay is still the address the retailer -- and so the
    courier -- has on file, which is what a courier's proof-of-recipient asks
    for. A forward's own To is the forwarder's inbox, not the order's, so it
    is left blank rather than recorded wrongly.
    """
    if rp.is_forward(msg):
        return None
    m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", decode_str(msg.get("To", "")) or "")
    return m.group(0).lower() if m else None


def email_key(msg, fallback=None) -> str:
    """A permanent name for one email, so the app knows it has read it.

    Emails used to be named by their position in the inbox (the IMAP sequence
    number), which is not permanent: archiving or deleting any earlier email
    moves every later one down, so the next scan met emails it had already
    applied under new names and applied them again -- harmless for a dispatch,
    but a refund was added to its order a second time. And each inbox numbers
    its mail separately, so an email in one could be skipped as already done
    because a different email sat at the same position in the other.

    The Message-ID header is the sender's own name for the email and never
    changes. Without one, the sender, date and subject together stand in for
    it; only with neither is the inbox position used.
    """
    mid = str(msg.get("Message-ID", "") or "").strip().strip("<>").strip()
    if mid:
        basis = "id:" + mid
    else:
        parts = [str(msg.get(h, "") or "").strip() for h in ("From", "Date", "Subject")]
        if not (parts[0] and parts[1]):
            return str(fallback)
        basis = "hdr:" + "\n".join(parts)
    return "m" + hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()[:20]


# What a plan can change: the actions the Fetcher lets you tick.
_CHANGES = ("save", "expense", "cancel_expense")


# Stands in for the merchant until a forwarded email's body says who sent it.
_FORWARD = "__forward__"


class MerchantParser:
    name = "Unknown"

    # Subclasses override these
    _confirmed_subj = []
    _shipped_subj   = []
    _cancelled_subj = []
    _confirmed_body = []
    _shipped_body   = []
    _cancelled_body = []

    def detect_status(self, subject, text):
        sl = subject.lower()
        tl = text.lower()
        for kw in self._shipped_subj:
            if kw in sl: return "shipped"
        for kw in self._cancelled_subj:
            if kw in sl: return "cancelled"
        for kw in self._confirmed_subj:
            if kw in sl: return "confirmed"
        for kw in self._shipped_body:
            if kw in tl: return "shipped"
        for kw in self._cancelled_body:
            if kw in tl: return "cancelled"
        for kw in self._confirmed_body:
            if kw in tl: return "confirmed"
        return None

    def extract_order_number(self, subject, text):
        # Default: try generic patterns
        return generic_order_number(subject, text)

    def extract_extras(self, subject, text, html, status):
        data = {}
        amount = find_amount(text)
        if amount:
            data["amount"] = amount
        # Item description
        desc = extract_item_description(html, text)
        if desc:
            data["item_description"] = desc
        if status == "shipped":
            # 1. Try HTML links first (most reliable — carrier URL reveals both number and carrier)
            tracking, carrier, tracking_url = find_tracking_in_html(html)
            # 2. Fall back to text patterns
            if not tracking:
                tracking, carrier, tracking_url = find_tracking_in_text(text)
            # 3. If we have a number but no carrier yet, try keyword scan on body text
            if tracking and not carrier:
                carrier_kw, url_tpl_kw = detect_carrier_from_text(text)
                if carrier_kw:
                    carrier = carrier_kw
                    tracking_url = url_tpl_kw.format(tracking) if url_tpl_kw else tracking_url
            # 4. If we have carrier but still no URL, build it from CARRIER_KEYWORDS
            if tracking and carrier and not tracking_url:
                for _, (name, tpl) in CARRIER_KEYWORDS.items():
                    if name == carrier:
                        tracking_url = tpl.format(tracking)
                        break
            if tracking:
                data["tracking_number"] = tracking
                data["carrier"]         = carrier
                data["tracking_url"]    = tracking_url
        return data


class AmazonParser(MerchantParser):
    name = "Amazon"
    _ORDER_RE  = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
    _TRACK_RE  = re.compile(r"TBA\d{12,17}|\b[A-Z]{2}\d{9}AU\b|JD\d{18}")

    _shipped_subj   = ["shipped", "on its way", "dispatched", "out for delivery"]
    _cancelled_subj = ["cancelled", "canceled", "refund"]
    _confirmed_subj = ["order", "purchase", "confirmation"]
    _shipped_body   = ["your package", "your shipment", "has been shipped"]
    _cancelled_body = ["has been cancelled", "order cancellation", "your refund"]
    _confirmed_body = ["order placed", "order confirmed", "thank you for your order"]

    def extract_order_number(self, subject, text):
        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        return m.group(1) if m else None

    def extract_extras(self, subject, text, html, status):
        data = super().extract_extras(subject, text, html, status)
        # Amazon-specific tracking overrides generic
        tm = self._TRACK_RE.search(text)
        if tm and status == "shipped":
            tracking = tm.group(0)
            data["tracking_number"] = tracking
            if tracking.startswith("TBA"):
                data["carrier"] = "Amazon Logistics"
                data["tracking_url"] = f"https://track.amazon.com.au/tracking/{tracking}"
            else:
                data["carrier"] = "Australia Post"
                data["tracking_url"] = f"https://auspost.com.au/mypost/track/#/details/{tracking}"
        return data


class ShopifyParser(MerchantParser):
    name = "Shopify"
    # Shopify order numbers: #1234 up to #99999 (some stores use 5+ digits)
    _ORDER_RE = re.compile(r"#(\d{3,7})\b")

    _shipped_subj   = ["shipped", "on its way", "dispatched", "fulfilled", "out for delivery"]
    _cancelled_subj = ["cancelled", "canceled", "refund"]
    _confirmed_subj = ["confirmed", "received", "placed", "thank you", "order confirmation"]
    _shipped_body   = ["your order is on", "has been shipped", "tracking number"]
    _cancelled_body = ["has been cancelled", "cancellation"]
    _confirmed_body = ["order confirmed", "thank you for your purchase"]

    def detect_status(self, subject, text):
        result = super().detect_status(subject, text)
        return result or "confirmed"  # Shopify emails almost always orders

    def extract_order_number(self, subject, text):
        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        return ("#" + m.group(1)) if m else generic_order_number(subject, text)


class TargetParser(MerchantParser):
    name = "Target"

    _shipped_subj   = ["shipped", "dispatched", "on its way", "delivered", "on the way", "your order is on its way"]
    _cancelled_subj = ["cancelled", "canceled", "refund", "cancellation"]
    _confirmed_subj = ["confirmed", "placed", "received", "thank you", "order confirmation", "we've got your order", "we have your order"]
    _shipped_body   = ["your order has been dispatched", "has been shipped", "tracking number", "tracking id", "on its way", "your parcel", "your order is on its way", "has been shipped", "gopeople", "australia post", "couriers please", "startrack"]
    _cancelled_body = ["has been cancelled", "cancellation", "your refund"]
    _confirmed_body = ["order confirmed", "thank you for your order", "order placed", "we've received your order", "we have received your order"]

    # No custom extract_order_number — uses generic from base class


class KmartParser(TargetParser):
    name = "Kmart"


class BigWParser(TargetParser):
    name = "BigW"


class JBHifiParser(MerchantParser):
    name = "JBHiFi"
    # Matches "JB-25783285" or plain numeric order numbers
    _ORDER_RE = re.compile(r"Order\s+#?(JB-\d{6,10}|\d{6,12})\b", re.IGNORECASE)
    # "Order #JB-... placed on 3 Jun 2026"
    _PLACED_RE = re.compile(r"placed\s+on\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", re.IGNORECASE)
    # Product line: "<name>  x <qty>" (space required before the x so we don't
    # trip on a trailing 'x' inside a word like "Box")
    _ITEM_RE = re.compile(r"([A-Za-z0-9][^\n$]{5,140}?)\s+[x×]\s*(\d+)\b")
    # "Order total (inc GST)  $59.99" — value may sit on the next line
    _TOTAL_RE = re.compile(r"order\s+total\s*\(inc\s+gst\)[^\d$]*\$?([\d,]+\.\d{2})", re.IGNORECASE)
    # Genuine Australia Post tracking code, present only on real dispatch emails
    _TRACK_RE = re.compile(r"\b[A-Z]{2}\d{9}AU\b")

    # Shipped/delivered are judged from the SUBJECT only. The body always shows
    # the order-timeline step labels ("Confirmed / On the way / Tax Invoice"),
    # so body text must NOT be used to infer shipped status.
    _shipped_subj   = ["on its way", "on the way", "shipped", "has shipped",
                       "dispatched", "out for delivery"]
    _delivered_subj = ["delivered", "has been delivered"]

    def detect_status(self, subject, text):
        sl = subject.lower()
        # Skip cancelled emails entirely — don't import them
        if any(kw in sl for kw in ("cancelled", "canceled", "cancellation")):
            return None
        if any(kw in sl for kw in self._delivered_subj):
            return "delivered"
        # Shipped: trust the subject, or a genuine AusPost tracking code in body
        if any(kw in sl for kw in self._shipped_subj):
            return "shipped"
        if self._TRACK_RE.search(text):
            return "shipped"
        # Any JB Hi-Fi email with an order number is at least a confirmed order
        if self._ORDER_RE.search(subject) or self._ORDER_RE.search(text):
            return "confirmed"
        return None

    def extract_order_number(self, subject, text):
        for src in (subject, text):
            m = self._ORDER_RE.search(src)
            if m:
                return m.group(1)
        return generic_order_number(subject, text)

    def _extract_item_qty(self, text):
        """Pull the product name and quantity from the '<name>  x <qty>' line."""
        for m in self._ITEM_RE.finditer(text):
            name = _clean_description(m.group(1))
            if _is_candidate(name):
                return name, int(m.group(2))
        return None, None

    def extract_extras(self, subject, text, html, status):
        data = super().extract_extras(subject, text, html, status)

        # Amount — JB shows "Order total (inc GST)", prefer it over subtotal
        m = self._TOTAL_RE.search(text)
        if m:
            data["amount"] = float(m.group(1).replace(",", ""))

        # Item + quantity from the product line ("… Booster Bundle  x 1")
        item, qty = self._extract_item_qty(text)
        if item:
            data["item_description"] = item
        if qty:
            data["quantity"] = qty

        # Order date — "placed on 3 Jun 2026" is more accurate than the email date
        m = self._PLACED_RE.search(text)
        if m:
            d = _parse_date_str(m.group(1))
            if d:
                data["order_date"] = d

        return data


PARSERS = {
    "amazon":  AmazonParser(),
    "target":  TargetParser(),
    "kmart":   KmartParser(),
    "shopify": ShopifyParser(),
    "bigw":    BigWParser(),
    "jbhifi":  JBHifiParser(),
}


# ── IMAP account helpers ──────────────────────────────────────────────────────

def _get_imap_accounts(imap_cfg: dict) -> list:
    """Return list of account dicts, supporting both old (single) and new (accounts array) formats."""
    accounts = imap_cfg.get("accounts", [])
    if accounts:
        return [a for a in accounts
                if a.get("username") and a.get("password")
                and "your_email" not in a.get("username", "")]
    # Backward compat: credentials at top level
    username = imap_cfg.get("username", "")
    password = imap_cfg.get("password", "")
    if username and password and "your_email" not in username:
        return [{"host": imap_cfg.get("host", "imap.gmail.com"),
                 "port": int(imap_cfg.get("port", 993)),
                 "username": username, "password": password}]
    return []


# ── Main checker ──────────────────────────────────────────────────────────────

def _is_gmail(mail) -> bool:
    """Whether this server offers Gmail's own search."""
    return "X-GM-EXT-1" in (getattr(mail, "capabilities", ()) or ())


def _gmail_window(since=None, before_exclusive=None) -> str:
    """The same date window in Gmail's search syntax.

    after:/before: line up exactly with IMAP SINCE/BEFORE -- checked against the
    real mailbox, the two return the same 639 messages with nothing either side.
    """
    parts = []
    if since:
        parts.append("after:" + str(since)[:10].replace("-", "/"))
    if before_exclusive:
        parts.append("before:" + str(before_exclusive)[:10].replace("-", "/"))
    return " ".join(parts)


_BODY_BATCH = 50


class EmailChecker:
    def __init__(self, config, days_override=None):
        self.config        = config
        self.imap_cfg      = config.get("imap", {})
        self.merchants     = config.get("merchants", {})
        self.days_override = days_override
        # Downloads that failed during the last check: Gmail drops the
        # connection now and then, and a check that lost part of its window
        # must not report itself as up to date.
        self.fetch_failures = 0

    def check_and_process(self):
        accounts = _get_imap_accounts(self.imap_cfg)
        if not accounts:
            raise ValueError("No email accounts configured — go to Settings")
        days  = self.days_override if self.days_override is not None else int(self.imap_cfg.get("scan_days_back", 30))
        total = 0
        for account in accounts:
            try:
                total += self._check_account(account, days)
            except Exception as e:
                print(f"Error checking {account.get('username','?')}: {e}")
                self.fetch_failures += 1
        return total

    @property
    def skip_promotions(self) -> bool:
        """Leave out what Gmail has classified as marketing. On by default; it
        halves the work and kept all 11 real orders on the mailbox it was
        measured against, but it is Gmail's judgement, so it can be turned off."""
        return bool(self.imap_cfg.get("skip_promotions", True))

    def _check_account(self, account: dict, days: int) -> int:
        host     = account.get("host", "imap.gmail.com")
        port     = int(account.get("port", 993))
        username = account.get("username", "")
        password = account.get("password", "")

        ctx  = ssl.create_default_context()
        mail = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
        mail.login(username, password)
        mail.select("INBOX")

        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
        count = 0

        # Same shape as the Fetcher, and for the same reason: asking the server
        # about the sender cannot find an order forwarded by iCloud Hide My
        # Email, so the window is chosen by date and the parsers decide locally
        # from the headers. Bodies are pulled in batches because it is the round
        # trip that costs -- one at a time this took four minutes where batched
        # it takes half of one.
        wanted = []
        since_ymd = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        for seq, head in self._headers_in_window(
                mail, f"SINCE {since}", _gmail_window(since=since_ymd)):
            found = rp.find_parser(head)
            if found is None:
                if rp.is_forward(head):
                    # Who sent the original is in the body, not the headers.
                    wanted.append((seq, _FORWARD, None))
                continue
            merchant_name = self._merchant_key(found)
            cfg = self.merchants.get(merchant_name)
            if cfg is not None and not cfg.get("enabled", True):
                continue
            # The registry already claimed it; the legacy table is only the
            # fallback for mail the registry cannot parse. Requiring an entry in
            # it skipped EB Games, Nike, Mattel, Bandai, Toymate and JB NZ
            # outright -- their parsers existed and never ran.
            parser = PARSERS.get(merchant_name.lower())
            # An email already applied is not downloaded again: its permanent
            # name is in its headers. Every scan used to pull the full body of
            # every order email in the window -- a month of them, every five
            # minutes -- only for the ledger to recognise each one and do
            # nothing, until Gmail began dropping the connection mid-download.
            if database.email_applied(f"{merchant_name}:{email_key(head, seq)}"):
                continue
            wanted.append((seq, merchant_name, parser))

        for i in range(0, len(wanted), _BODY_BATCH):
            chunk = wanted[i:i + _BODY_BATCH]
            bodies = self._bodies(mail, [seq for seq, _, _ in chunk])
            for seq, merchant_name, parser in chunk:
                msg = bodies.get(seq)
                if msg is None:
                    continue
                try:
                    if self._process(msg, seq, merchant_name, parser):
                        count += 1
                except Exception as e:
                    logger.warning("could not process message %s: %s", seq, e)

        mail.close()
        mail.logout()
        return count

    # ── Dry-run fetch for the review-before-import ("Fetcher") flow ──────────

    def collect_candidates(self, merchant_filter=None, since=None, before=None,
                           account_filter=None):
        """Fetch + parse order emails WITHOUT writing anything.

        Returns a list of candidate dicts the user can review and cherry-pick,
        each carrying the full order/items payload needed to commit it later plus
        `already_imported` so re-fetching a range doesn't look like new orders.
        `since`/`before` are YYYY-MM-DD; `merchant_filter` limits to one merchant
        and `account_filter` (a username) to one mailbox.
        """
        accounts = _get_imap_accounts(self.imap_cfg)
        if not accounts:
            raise ValueError("No email accounts configured — go to Settings")

        if account_filter:
            wanted = str(account_filter).strip().lower()
            accounts = [a for a in accounts
                        if (a.get("username") or "").lower() == wanted]
            if not accounts:
                # Better to say so than to silently scan every mailbox — the
                # user picked one deliberately.
                raise ValueError(f"No configured account matches {account_filter}")

        candidates = []
        seen_uids = set()
        for account in accounts:
            try:
                for cand in self._collect_account(account, merchant_filter, since, before):
                    if cand["email_uid"] in seen_uids:
                        continue
                    seen_uids.add(cand["email_uid"])
                    cand["account"] = account.get("username")
                    candidates.append(cand)
            except Exception as e:
                logger.warning("fetcher: account %s failed: %s", account.get("username", "?"), e)

        candidates = self._collapse_by_order(candidates)
        candidates.sort(key=lambda c: (c.get("order_date") or "", c.get("merchant") or ""), reverse=True)
        return candidates

    # Retailers send several emails per order (received, confirmed, invoice,
    # shipped) — one order, many messages.
    _STATUS_RANK = {"confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4, "refunded": 4}

    @classmethod
    def _collapse_by_order(cls, candidates):
        """One row per real order, not per email.

        Kmart alone sends up to four emails for a single order, and each parses
        differently — the invoice carries the line items, the confirmation the
        total, the dispatch the tracking. Shown separately they look like
        duplicate orders and each row is missing something. Merged, the richest
        value for each field wins and the status advances to the furthest one
        reached, which also matches how save_order_record merges on import.
        """
        merged, order = {}, []
        for cand in candidates:
            key = (cand.get("merchant"), cand.get("order_number"))
            if not key[1]:                       # no order number: can't group
                order.append(cand)
                continue
            if key not in merged:
                cand["email_count"] = 1
                merged[key] = cand
                order.append(cand)
                continue
            cls._merge_candidate(merged[key], cand)
        return order

    @classmethod
    def _merge_candidate(cls, base, extra):
        base["email_count"] = base.get("email_count", 1) + 1

        # Advance to the furthest status reached (shipped beats confirmed).
        if (cls._STATUS_RANK.get(extra.get("status"), 0)
                > cls._STATUS_RANK.get(base.get("status"), 0)):
            base["status"] = extra["status"]
            base["order"]["status"] = extra["status"]

        # Fill anything the base is missing from the other email.
        for field in ("item_description", "amount", "quantity", "order_date"):
            if base.get(field) in (None, "") and extra.get(field) not in (None, ""):
                base[field] = extra[field]
        for field, value in (extra.get("order") or {}).items():
            if base["order"].get(field) in (None, "") and value not in (None, ""):
                base["order"][field] = value

        # Line items only come from the invoice — take them if we have none.
        if not base.get("items") and extra.get("items"):
            base["items"] = extra["items"]

        # A merged row is only "already imported" if every part of it was, and
        # only flagged for review if nothing in the group parsed cleanly.
        base["already_imported"] = base.get("already_imported") and extra.get("already_imported")
        if not extra.get("needs_review"):
            base["needs_review"] = False
            base["review_reasons"] = []

        # Importing the row applies every email in it, oldest first -- the
        # confirmation before the dispatch before the refund, as the scan would.
        base["plans"] = (base.get("plans") or []) + (extra.get("plans") or [])
        base["selectable"] = bool(base.get("selectable") or extra.get("selectable"))
        pending = [p for p in base["plans"]
                   if p["action"] in _CHANGES and not EmailChecker._plan_applied(p)]
        if pending:
            newest = max(pending, key=lambda p: p.get("received_at") or "")
            base["note"] = newest.get("note") or base.get("note")
            base["action"] = newest["action"]

    @staticmethod
    def _imap_date(ymd):
        return datetime.strptime(ymd[:10], "%Y-%m-%d").strftime("%d-%b-%Y")

    @staticmethod
    def _seq_of(response_part):
        """The sequence number a FETCH response line belongs to.

        A batched FETCH answers with b'123 (BODY[HEADER.FIELDS (...)] {456}'
        followed by the headers, and the number at the front is the only thing
        tying the two together.
        """
        try:
            return response_part.split(b" ", 1)[0].decode()
        except Exception:
            return None

    def _window_seqs(self, mail, date_clause, gmail_window=None):
        """The messages to consider, narrowed by Gmail's own sorting when it can be.

        Roughly half of everything in a window is marketing the retailers sent,
        and their parsers claim it — those messages are genuinely from BIG W —
        so the body has to be read before it can be ruled out. Gmail has already
        sorted them into Promotions, and asking it to leave those out cuts the
        set in half before a single byte of body is fetched.

        Only ever removes what Gmail itself calls marketing. Verified on the
        real mailbox: 639 messages in a three-day window become 327, and all 11
        of the actual orders survive. It is still a judgement made by Gmail
        rather than by us, so `imap.skip_promotions: false` turns it off, and
        anything unexpected — no Gmail extension, a rejected query — falls back
        to the plain date search rather than returning nothing.
        """
        if gmail_window and self.skip_promotions and _is_gmail(mail):
            try:
                _, data = mail.search(None, "X-GM-RAW", f'"{gmail_window} -category:promotions"')
                if data and data[0]:
                    return data[0].split()
                # An empty answer is a real answer here, but only if the plain
                # search agrees the window is empty -- otherwise the query was
                # wrong and silence would look like "no orders".
                logger.info("gmail search returned nothing; confirming with a plain search")
            except Exception as e:
                logger.warning("gmail search unavailable (%s) — using the plain date search", e)
        try:
            _, data = mail.search(None, f"({date_clause.strip()})" if date_clause.strip() else "ALL")
        except Exception as e:
            logger.warning("mailbox search failed: %s", e)
            return []
        return data[0].split() if data and data[0] else []

    def _headers_in_window(self, mail, date_clause, gmail_window=None, batch=200):
        """Every message in the date range, as (seq, header-only Message).

        Fetched headers-first on purpose. Deciding the sender server-side does
        not work: an order forwarded by iCloud Hide My Email arrives from
        noreply_bigw_at_bigw_com_au_<hash>@icloud.com, and Gmail's FROM search
        matches neither "bigw.com.au" nor "bigw_com_au" against it — only the
        display name, which is not something the config knows. Every real order
        was invisible while 226 newsletters sent direct from the retailer came
        through, which is exactly backwards.

        So the sender is judged here, by the same parsers that will read the
        message, against the same headers they match on. It also means the full
        body is only ever downloaded for something that is actually an order —
        the old path pulled all 226 in full just to discard them.
        """
        seqs = self._window_seqs(mail, date_clause, gmail_window)
        if not seqs:
            return []
        out = []
        for i in range(0, len(seqs), batch):
            chunk = seqs[i:i + batch]
            try:
                _, resp = mail.fetch(b",".join(chunk),
                                     "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            except Exception as e:
                logger.warning("header fetch failed for a batch: %s", e)
                self.fetch_failures += 1
                continue
            for part in resp or []:
                if not isinstance(part, tuple) or len(part) < 2:
                    continue
                seq = self._seq_of(part[0])
                if seq is None:
                    continue
                try:
                    out.append((seq, email.message_from_bytes(part[1])))
                except Exception:
                    continue
        return out

    def _bodies(self, mail, seqs):
        """Full messages for these sequence numbers, keyed by sequence number.

        One FETCH for the lot. The server answers out of order and interleaves
        closing parens, so each block is tied back by the number it opens with.
        """
        if not seqs:
            return {}
        try:
            _, resp = mail.fetch(",".join(seqs).encode(), "(RFC822)")
        except Exception as e:
            logger.warning("body fetch failed for a batch of %d: %s", len(seqs), e)
            self.fetch_failures += 1
            return {}
        out = {}
        for part in resp or []:
            if not isinstance(part, tuple) or len(part) < 2:
                continue
            seq = self._seq_of(part[0])
            if seq is None:
                continue
            try:
                out[seq] = email.message_from_bytes(part[1])
            except Exception:
                continue
        return out

    def _merchant_key(self, parser):
        """The config's spelling of this parser's merchant.

        email_uid is built from it, and a uid that changes shape would make
        every already-imported order look new again.
        """
        wanted = (getattr(parser, "merchant", "") or "").lower()
        for name in self.merchants:
            if name.lower() == wanted:
                return name
        return getattr(parser, "merchant", "") or "Unknown"

    def _collect_account(self, account, merchant_filter, since, before):
        host = account.get("host", "imap.gmail.com")
        port = int(account.get("port", 993))
        ctx = ssl.create_default_context()
        mail = imaplib.IMAP4_SSL(host, port, ssl_context=ctx)
        mail.login(account.get("username", ""), account.get("password", ""))
        # Read-only: fetching for review must not mark a mailbox as read.
        mail.select("INBOX", readonly=True)

        criteria = []
        if since:
            criteria.append(f"SINCE {self._imap_date(since)}")
        if before:
            # IMAP BEFORE is exclusive, so +1 day includes the chosen 'to' date.
            end = datetime.strptime(before[:10], "%Y-%m-%d") + timedelta(days=1)
            criteria.append(f"BEFORE {end.strftime('%d-%b-%Y')}")
        date_clause = " ".join(criteria)
        gmail = _gmail_window(
            since=since,
            before_exclusive=(datetime.strptime(before[:10], "%Y-%m-%d") + timedelta(days=1)
                              ).strftime("%Y-%m-%d") if before else None)

        out = []
        try:
            # Decide from the headers first, then pull the bodies together.
            # A parser matches every newsletter its retailer sends as well as
            # the receipts -- they really are from BIG W -- so roughly 500 of
            # the 639 messages in a three-day window get this far, and only the
            # body says which are orders. Fetched one at a time that is half a
            # second each and four minutes of waiting; asked for in batches the
            # same messages cost 0.07s each, because it is the round trip that
            # costs, not the bytes.
            wanted = []
            for seq, head in self._headers_in_window(mail, date_clause, gmail):
                parser = rp.find_parser(head)
                if parser is None:
                    if rp.is_forward(head):
                        wanted.append((seq, _FORWARD))
                    continue
                merchant_name = self._merchant_key(parser)
                if merchant_filter and merchant_name.lower() != merchant_filter.lower():
                    continue
                if not self.merchants.get(merchant_name, {}).get("enabled", True):
                    continue
                wanted.append((seq, merchant_name))

            for i in range(0, len(wanted), _BODY_BATCH):
                chunk = wanted[i:i + _BODY_BATCH]
                bodies = self._bodies(mail, [seq for seq, _ in chunk])
                for seq, merchant_name in chunk:
                    msg = bodies.get(seq)
                    if msg is None:
                        continue
                    try:
                        cand = self._build_candidate(msg, seq, merchant_name)
                        if cand:
                            out.append(cand)
                    except Exception as e:
                        logger.warning("could not read message %s: %s", seq, e)
        finally:
            try:
                mail.close()
                mail.logout()
            except Exception:
                pass
        return out

    def _build_candidate(self, msg, uid, merchant_name):
        """Parse one message into a review candidate, or None if it isn't a
        recognisable order. Never writes.

        The candidate carries the email's plan -- exactly what the inbox scan
        would do with it -- and importing it carries out that plan. It used to
        carry a bare order payload saved as-is, which skipped every rule the
        scan applies: a courier's "delivered" notice became an order of its own
        with no number and no total, a Red Line Club membership went into stock
        when it is an expense, and a personal store's order could be imported.
        """
        plan = self._plan(msg, uid, merchant_name, enrich=False)
        if plan is None or plan["action"] == "legacy":
            return None
        order = plan.get("order") or {}
        applied = self._plan_applied(plan)
        return {
            "email_uid":         plan["email_uid"],
            "merchant":          plan["merchant"],
            "order_number":      plan["order_number"],
            "item_description":  order.get("item_description") or plan.get("description"),
            "amount":            order.get("amount") if order else plan.get("amount"),
            "currency":          order.get("currency"),
            "original_amount":   order.get("original_amount"),
            "original_currency": order.get("original_currency"),
            "fx_rate":           order.get("fx_rate"),
            "quantity":          order.get("quantity"),
            "status":            plan["status"],
            "order_date":        order.get("order_date") or parse_email_date(plan["date"]),
            "email_subject":     plan["subject"],
            "needs_review":      plan["needs_review"],
            "review_reasons":    plan["review_reasons"],
            "action":            plan["action"],
            "note":              plan["note"],
            "already_imported":  applied,
            "selectable":        plan["action"] in _CHANGES and not applied,
            "order":             order,
            "items":             plan.get("items") or [],
            "plans":             [plan],
        }

    @staticmethod
    def _plan_applied(plan) -> bool:
        """Whether what this plan would do is already in the ledger."""
        action = plan["action"]
        if action == "save":
            return database.email_applied(plan["email_uid"])
        if action == "expense":
            return database.is_skipped_order(plan["merchant"], plan["order_number"]) == "expense"
        if action == "cancel_expense":
            return not database.order_expenses_exist(plan["merchant"], plan["order_number"])
        return False

    def _ledger_plan(self, rec, date_hdr, r):
        """What the business rules make of an order, without writing anything.

        Supplies and memberships are expenses, not stock; personal items stay
        out. `proceed` is False when nothing on the order is left to record as
        an order. Trims `rec` to its stock lines, as the import needs it."""
        import ledger_rules
        out = {"proceed": True, "expenses": [], "skip_as": None, "drop_expenses": False, "skipped": None}
        skipped = database.is_skipped_order(rec.merchant, rec.order_number)
        if skipped:
            out.update(proceed=False, skipped=skipped,
                       drop_expenses=(skipped == "expense" and rec.status == "cancelled"))
            return out
        if not rec.items or rec.status not in ("confirmed", "shipped", "delivered"):
            return out
        date = rec.order_date or parse_email_date(date_hdr)
        stock, kept_out, expenses = [], 0.0, []
        for it in rec.items:
            kind, cat = ledger_rules.classify(rec.merchant, it.name, r)
            if kind == "stock":
                stock.append(it)
                continue
            value = (it.unit_price or 0) * (it.quantity or 1)
            kept_out += value
            if kind == "expense":
                expenses.append((it, cat, value))
        if not expenses and len(stock) == len(rec.items):
            return out

        def booked(name, amount, cat):
            return {"merchant": rec.merchant, "order_number": rec.order_number or "",
                    "name": name, "amount": round(float(amount or 0), 2), "category": cat, "date": date}

        if not stock and rec.order_number:
            # Nothing on it is stock. A supplies order is booked at what it
            # cost in full, delivery included; a personal one is not booked.
            whole = rec.total if rec.total is not None else kept_out
            for it, cat, value in expenses:
                share = whole * (value / kept_out) if kept_out else value
                out["expenses"].append(booked(it.name, share, cat))
            out.update(proceed=False, skip_as="expense" if expenses else "personal")
            return out
        for it, cat, value in expenses:
            out["expenses"].append(booked(it.name, value, cat))
        rec.items = stock
        if rec.total is not None:
            rec.total = round(max(0.0, rec.total - kept_out), 2)
        out["proceed"] = bool(stock) or rec.status != "confirmed"
        return out

    def _apply_ledger_rules(self, rec, date_hdr) -> bool:
        """Keep personal purchases out, and book supplies and memberships as
        expenses rather than stock. False means: record nothing more."""
        import ledger_rules
        r = ledger_rules.rules(self.config)
        if ledger_rules.is_personal_store(rec.merchant, r):
            return False
        ledger = self._ledger_plan(rec, date_hdr, r)
        self._apply({"action": "rules", "merchant": rec.merchant, "order_number": rec.order_number,
                     "expenses": ledger["expenses"], "skip_as": ledger["skip_as"],
                     "drop_expenses": ledger["drop_expenses"]})
        return ledger["proceed"]

    def _plan(self, msg, uid, merchant_name, enrich=True):
        """Decide what one email means for the ledger, without writing it.

        None for mail that is not an order at all; {"action": "legacy"} when
        only the old keyword parsers can read it; otherwise a plan naming the
        email and what to do about it. `save` writes or merges an order,
        `expense` books supplies or a membership, `cancel_expense` takes a
        cancelled supplies order's expense back out. `personal`, `skip`,
        `unmatched`, `review` and `refund_unknown` record nothing.

        The inbox scan carries a plan out at once (`_apply`); the Fetcher shows
        it first and carries it out when ticked, so both do the same thing.
        `enrich` lets the scan ask Kmart for the full product names, which the
        Fetcher -- promising to write nothing -- does not.
        """
        key = email_key(msg, uid)          # the email as it sits in the inbox
        msg = rp.unwrap_forward(msg)
        if merchant_name == _FORWARD:
            found = rp.find_parser(msg)
            if found is None:
                return None
            merchant_name = self._merchant_key(found)
            cfg = self.merchants.get(merchant_name)
            if cfg is not None and not cfg.get("enabled", True):
                return None
        subject  = decode_str(msg.get("Subject", ""))
        from_hdr = msg.get("From", "")
        date_hdr = msg.get("Date", "")
        email_uid = f"{merchant_name}:{key}"
        plan = {"email_uid": email_uid, "merchant": merchant_name, "order_number": None,
                "status": None, "subject": subject, "from": from_hdr, "date": date_hdr,
                "received_at": _email_timestamp(date_hdr), "needs_review": False,
                "review_reasons": [], "expenses": [], "skip_as": None, "drop_expenses": False,
                "order": None, "items": [], "kmart_ref": None, "linked": False, "note": ""}

        parser_v2 = rp.find_parser(msg)
        if parser_v2 is None:
            return {**plan, "action": "legacy", "_msg": msg}
        rec = parser_v2.parse(msg)
        if enrich and rec.merchant == "Kmart" and rec.items:
            # Kmart truncates product names in email. Resolve the FULL name at
            # ingestion via the order's tokenized tracking link (getOrderByHash
            # gives the untruncated name + live status + tracking -- once the
            # order ships). Fall back to the SKU cache / product API.
            try:
                import kmart_order
                _, k_html = get_email_body(msg)
                kmart_order.enrich_from_email(rec.items, k_html, database)
            except Exception as e:
                logger.warning("kmart order enrichment skipped: %s", e)
            try:
                import kmart_lookup
                kmart_lookup.enrich_items(rec.items, database)
            except Exception as e:
                logger.warning("kmart name enrichment skipped: %s", e)
        elif enrich and rec.merchant == "Kmart" and rec.order_number:
            # The invoice is the only Kmart email carrying line items, and it
            # arrives while the order is still unshipped -- exactly when the
            # guest order route returns no items to resolve names against. Every
            # LATER Kmart email carries the same ?h= hash, so repair the names
            # already in the database from here instead.
            try:
                _repair_truncated_kmart_names(msg, rec.order_number)
            except Exception as e:
                logger.warning("kmart name repair skipped: %s", e)
        logger.info(
            "parse ok=%s merchant=%s uid=%s status=%s order=%s items=%d review=%s",
            rec.status is not None, rec.merchant, email_uid, rec.status,
            rec.order_number, len(rec.items), rec.needs_review,
        )
        if not _looks_like_an_order(rec):
            # A catalogue is not a receipt that went wrong; logging it as a
            # failure buries the handful of real ones worth looking at.
            logger.debug("not an order, skipping: %s", subject[:80])
            return None
        import ledger_rules
        r = ledger_rules.rules(self.config)
        plan.update(merchant=rec.merchant, order_number=rec.order_number, status=rec.status)
        if ledger_rules.is_personal_store(rec.merchant, r):
            return {**plan, "action": "personal", "note": "Personal store, kept out of the ledger"}
        plan.update(needs_review=bool(rec.needs_review), review_reasons=list(rec.review_reasons or []))
        if rec.status is None:
            return {**plan, "action": "review", "note": "Couldn't tell what this email says"}
        if not rec.order_number and rec.tracking_number:
            # A courier's notice names the parcel, not the order: find the
            # order that parcel belongs to.
            known = database.find_order_by_tracking(rec.tracking_number)
            if known is None and getattr(rec, "courier_from", None):
                known = database.sole_untracked_order_from(rec.courier_from)
            if known is None:
                return {**plan, "action": "unmatched",
                        "note": "Courier notice, but no order in the ledger has this parcel"}
            rec.order_number, rec.merchant = known["order_number"], known["merchant"]
            plan.update(merchant=rec.merchant, order_number=rec.order_number, linked=True)

        ledger = self._ledger_plan(rec, date_hdr, r)
        plan.update(expenses=ledger["expenses"], skip_as=ledger["skip_as"],
                    drop_expenses=ledger["drop_expenses"])
        if not ledger["proceed"]:
            spent = round(sum(e["amount"] for e in ledger["expenses"]), 2)
            if ledger["expenses"]:
                cats = sorted({e["category"] for e in ledger["expenses"]})
                return {**plan, "action": "expense", "amount": spent,
                        "description": "; ".join(e["name"] for e in ledger["expenses"]),
                        "note": f"Booked as an expense ({', '.join(cats)}), not stock"}
            if ledger["drop_expenses"]:
                return {**plan, "action": "cancel_expense",
                        "note": "Cancelled, so its expense comes back off the books"}
            if ledger["skipped"] == "expense":
                return {**plan, "action": "skip", "note": "Already booked as an expense"}
            return {**plan, "action": "skip", "note": "Personal items, kept out of the ledger"}

        kmart_ref = None
        if rec.merchant == "Kmart" and rec.order_number and \
                not database.get_track_ref("Kmart", rec.order_number):
            # The guest-tracking hash in the email is Kmart's own handle on the
            # order: the tracker asks Kmart with it for the status and the
            # parcel's Shippit code, which no Kmart email ever names.
            try:
                import kmart_order
                kmart_ref = kmart_order.extract_order_hash(get_email_body(msg)[1])
            except Exception as e:
                logger.warning("kmart order hash not read: %s", e)
        if rec.status == "refunded" and not database.order_on_record(rec.merchant, rec.order_number):
            # Money back on an order the ledger never saw -- bought before the
            # window. There is nothing for it to settle.
            return {**plan, "action": "refund_unknown",
                    "note": "Refund for an order that isn't in the ledger"}
        order = {
            "merchant":            rec.merchant,
            "order_number":        rec.order_number,
            "status":              rec.status,
            "item_description":    "; ".join(i.name for i in rec.items) or None,
            "amount":              rec.total,
            "currency":            rec.currency,
            "order_date":          rec.order_date or parse_email_date(date_hdr),
            "tracking_number":     rec.tracking_number,
            "tracking_url":        rec.tracking_url,
            "carrier":             rec.carrier,
            "delivery_method":     rec.delivery_method,
            "estimated_delivery":  rec.estimated_delivery,
            "pickup_location":     rec.pickup_location,
            "quantity":            sum(i.quantity for i in rec.items) or None,
            "email_subject":       subject,
            "email_from":          from_hdr,
            "email_received_date": date_hdr,
            "email_uid":           email_uid,
            "contact_email":       _order_address(msg),
            # A delivered email is dated when the parcel landed (or near
            # enough): that is when the stock it brings in arrived.
            "delivered_at":        _email_timestamp(date_hdr) if rec.status == "delivered" else None,
            # Likewise the dispatch: when it shipped, not when the app read it.
            "shipped_date":        _email_timestamp(date_hdr) if rec.status == "shipped" else None,
        }
        items = [{"name": i.name, "sku": i.sku, "quantity": i.quantity,
                  "unit_price": i.unit_price, "image_url": i.image_url} for i in rec.items]
        order["cancelled_items"] = [{"name": i.name, "sku": i.sku, "quantity": i.quantity,
                                     "unit_price": i.unit_price} for i in rec.cancelled_items]
        order["refund_amount"] = rec.refund_amount
        order = _to_base_currency(order, self.config)
        fx = order.get("fx_rate")
        if fx and order.get("original_currency"):
            # The total came across at the day's rate; the lines have to come
            # with it. Left in pounds, a £125 Topps box was stocked at A$125 --
            # under half what it cost.
            for it in items + order["cancelled_items"]:
                if it.get("unit_price") is not None:
                    it["unit_price"] = round(float(it["unit_price"]) * fx, 2)
            if order.get("refund_amount"):
                order["refund_amount"] = round(float(order["refund_amount"]) * fx, 2)
        plan.update(action="save", order=order, items=items, kmart_ref=kmart_ref)
        plan["note"] = self._save_note(plan)
        return plan

    @staticmethod
    def _save_note(plan) -> str:
        """One line saying what importing this email changes."""
        order, num = plan["order"], plan["order_number"]
        existing = database.find_order(plan["merchant"], num)
        extra = ""
        if plan.get("expenses"):
            spent = sum(e["amount"] for e in plan["expenses"])
            extra = f" · ${spent:,.2f} of it booked as an expense"
        if existing is None:
            return f"New order{extra}"
        ref = f"#{num}" if num else "the order"
        if plan["status"] == "refunded":
            amt = order.get("refund_amount")
            return f"Refund{f' of ${amt:,.2f}' if amt else ''} on {ref}"
        if plan["status"] == "cancelled":
            return f"Cancels {'part of ' if order.get('cancelled_items') else ''}{ref}"
        lead = "Parcel update: " if plan.get("linked") else "Updates "
        return f"{lead}{ref} → {plan['status']}{extra}"

    def _apply(self, plan) -> bool:
        """Carry out a plan from `_plan`. True when it changed the ledger."""
        if plan.get("needs_review"):
            database.record_parse_failure(plan["email_uid"], plan["merchant"], plan["subject"],
                                          plan["from"], plan["date"], plan["review_reasons"])
        changed = False
        if plan.get("drop_expenses"):
            changed = bool(database.drop_order_expenses(plan["merchant"], plan["order_number"]))
        for e in plan.get("expenses") or []:
            if database.record_order_expense(e["merchant"], e["order_number"], e["name"],
                                             e["amount"], e["category"], e["date"]):
                changed = True
        if plan.get("skip_as"):
            database.skip_order(plan["merchant"], plan["order_number"], plan["skip_as"])
        if plan.get("action") != "save":
            return changed
        saved = database.save_order_record(plan["order"], plan.get("items") or [])
        if plan.get("kmart_ref"):
            database.set_track_ref("Kmart", plan["order_number"], plan["kmart_ref"])
        return saved is not None or changed

    def _process(self, msg, uid, merchant_name, parser):
        plan = self._plan(msg, uid, merchant_name)
        if plan is None:
            return False
        if plan["action"] != "legacy":
            return self._apply(plan)
        msg = plan["_msg"]
        subject, from_hdr, date_hdr = plan["subject"], plan["from"], plan["date"]
        email_uid, merchant_name = plan["email_uid"], plan["merchant"]

        # ── Legacy keyword path ──────────────────────────────────────────────
        if parser is None:
            return False
        plain, html = get_email_body(msg)
        body_text   = html_to_text(html) if html else plain

        status = parser.detect_status(subject, body_text)
        logger.info("legacy parse merchant=%s uid=%s status=%s", merchant_name, email_uid, status)
        if not status:
            # Flag for manual review instead of silently dropping (Phase 1 req 4)
            database.record_parse_failure(
                email_uid, merchant_name, subject, from_hdr, date_hdr,
                ["no registered parser matched and legacy status detection failed"])
            return False

        order_number = parser.extract_order_number(subject, body_text)
        extras       = parser.extract_extras(subject, body_text, html, status)
        logger.info("legacy extract uid=%s order=%r tracking=%r carrier=%r",
                    email_uid, order_number, extras.get("tracking_number"), extras.get("carrier"))

        record = {
            "merchant":             merchant_name,
            "order_number":         order_number,
            "status":               status,
            "email_subject":        subject,
            "email_from":           from_hdr,
            "email_received_date":  date_hdr,
            "email_uid":            email_uid,
            "order_date":           parse_email_date(date_hdr),
            **extras,
        }

        result = database.upsert_order_by_uid(record)

        # Backfill item_description / order_date on already-recorded orders.
        if extras.get("item_description") or record.get("order_date"):
            database.fill_missing_items(
                email_uid,
                extras.get("item_description"),
                record.get("order_date"),
            )

        # Backfill tracking on already-recorded shipped orders.
        if extras.get("tracking_number"):
            database.fill_missing_tracking(
                email_uid,
                extras.get("tracking_number"),
                extras.get("carrier"),
                extras.get("tracking_url"),
            )

        return result
