"""Retailer email parsers (Phase 1).

Each retailer parser is a class implementing BaseRetailerParser, registered in
PARSER_REGISTRY via the @register decorator and selected by sender domain /
subject pattern. `parse_order_email(msg)` returns an OrderRecord, or None when
no registered parser recognises the sender.
"""
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime

# Invisible format characters retailers embed around numbers/codes — they
# silently break \b anchors and literal matching. Amazon wraps order numbers in
# BiDi isolates (U+2066/U+2069, U+202B); Target wraps item codes in zero-width
# non-joiners (U+200C).
_FORMAT_CHARS = re.compile("[%s]" % "".join(
    chr(c) for c in (
        [0x200B, 0x200C, 0x200D, 0x200E, 0x200F]   # zero-widths, LRM/RLM
        + list(range(0x202A, 0x202F))               # BiDi embedding/override (incl. RLE)
        + list(range(0x2066, 0x206A))               # BiDi isolates (FSI/LRI/RLI/PDI)
        + [0xFEFF, 0x00AD]                          # BOM, soft hyphen
    )
))


def _clean(s: str) -> str:
    return _FORMAT_CHARS.sub("", s or "")


def _decode_header(s):
    if not s:
        return ""
    out = []
    for part, enc in decode_header(s):
        out.append(part.decode(enc or "utf-8", errors="replace") if isinstance(part, bytes) else str(part))
    return "".join(out)


def _get_bodies(msg):
    """Return (plain_text, html) from a Message, skipping attachments."""
    plain, html = "", ""
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        ct = part.get_content_type()
        if "attachment" in str(part.get("Content-Disposition", "")):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        decoded = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ct == "text/plain" and not plain:
            plain = decoded
        elif ct == "text/html" and not html:
            html = decoded
    return plain, html


def _html_to_text(html: str) -> str:
    """Flatten HTML to newline-separated text (one line per element)."""
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "lxml").get_text(separator="\n")


_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
             "friday": 4, "saturday": 5, "sunday": 6}

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
           "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


# Carrier detection from tracking-number shape (most specific first)
_TRACKING_FORMATS = [
    (re.compile(r"^GPM[A-Z0-9]{5,}$"),          "GoPeople",         "https://www.gopeople.com.au/tracking/?code={}"),
    (re.compile(r"^TBA\d{9,}$"),                "Amazon Logistics", "https://track.amazon.com.au/tracking/{}"),
    (re.compile(r"^[A-Z]{2}\d{9}AU$"),          "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),
    (re.compile(r"^JD\d{16,}$"),                "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),
    (re.compile(r"^\d{2}[A-Z]{2,4}\d{7,10}$"),  "Australia Post",   "https://auspost.com.au/mypost/track/#/details/{}"),   # e.g. 36UAR00000001
    (re.compile(r"^CP[A-Z0-9]{6,}$"),           "Couriers Please",  "https://couriersplease.com.au/Track/Summary?consignmentNumber={}"),
    (re.compile(r"^PP[A-Za-z0-9]{8,15}$"),      "Couriers Please",  "https://couriersplease.com.au/Track/Summary?consignmentNumber={}"),  # e.g. PPAa00A0A0aaa
]


def _carrier_for(tracking_number: str):
    """Return (carrier, tracking_url) inferred from the number format, or (None, None)."""
    for pat, carrier, url_tpl in _TRACKING_FORMATS:
        if pat.match(tracking_number):
            return carrier, url_tpl.format(tracking_number)
    return None, None


def _resolve_relative_day(phrase: str, base_date):
    """Resolve 'today'/'tomorrow'/a weekday name relative to base_date → date or None."""
    p = phrase.strip().lower()
    if p == "today":
        return base_date
    if p == "tomorrow":
        return base_date + timedelta(days=1)
    if p in _WEEKDAYS:
        ahead = (_WEEKDAYS[p] - base_date.weekday()) % 7
        return base_date + timedelta(days=ahead or 7)
    return None


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class OrderItem:
    name: str
    sku: str | None = None
    quantity: int = 1
    unit_price: float | None = None
    image_url: str | None = None      # the retailer's own photo, from the email


@dataclass
class OrderRecord:
    merchant: str
    status: str | None = None            # confirmed | shipped | delivered | cancelled | refunded
    order_number: str | None = None
    order_date: str | None = None        # YYYY-MM-DD
    items: list = field(default_factory=list)
    total: float | None = None
    currency: str = "AUD"
    delivery_method: str | None = None   # delivery | pickup
    estimated_delivery: str | None = None
    pickup_location: str | None = None
    is_preorder: bool = False
    tracking_number: str | None = None
    carrier: str | None = None
    tracking_url: str | None = None
    needs_review: bool = False
    review_reasons: list = field(default_factory=list)
    # What a cancellation took away, when it was not the whole order. A
    # cancellation's own `items` are read the same way, so this is only needed
    # where an email lists the order AND says which part of it went.
    cancelled_items: list = field(default_factory=list)
    refund_amount: float | None = None   # money back, for status "refunded"
    # A courier's notice: who the parcel is from ("TOYMATE"), for when its
    # tracking number was never on the retailer's own email.
    courier_from: str | None = None

    def flag(self, reason: str):
        self.needs_review = True
        self.review_reasons.append(reason)


# ── Registry ──────────────────────────────────────────────────────────────────

PARSER_REGISTRY = []


def register(cls):
    PARSER_REGISTRY.append(cls())
    return cls


def sender_variants(pattern: str) -> tuple:
    """A configured sender domain, plus the spellings a relay rewrites it to.

    iCloud Hide My Email does not forward from the retailer's address. It mints
    one address per sender and folds the original into the local part, with the
    dots turned into underscores:

        noreply_bigw@bigw.com.au
        -> noreply_bigw_at_bigw_com_au_aaaaaaaaaaaaaa_00000000@icloud.com

    So "bigw.com.au" appears nowhere in the From header. The IMAP search finds
    nothing, and the parser that would have handled the mail perfectly is never
    offered it. The symptom is silence of the worst kind: a scan reporting
    hundreds of messages read and no orders found, with nothing to say which
    step dropped them.

    Both spellings are kept rather than only the underscore one, because a
    mailbox usually holds both — older orders sent direct, newer ones relayed.
    """
    dotted = pattern.replace(".", "_")
    return (pattern,) if dotted == pattern else (pattern, dotted)


class BaseRetailerParser:
    merchant = "Unknown"
    sender_domains = ()      # e.g. ("amazon.com.au",)

    # Confirmation emails carry the retailer's own photo of what was bought,
    # which beats going looking for one: it's the right product by construction.
    _IMAGE_RE = None         # matches a product-image URL for this retailer
    # Marks where the email stops describing the order and starts recommending
    # other things. Anything after it is not what the customer bought.
    _IMAGE_STOP = "you may also like"

    def matches(self, from_addr: str, subject: str) -> bool:
        fa = from_addr.lower()
        return any(v in fa for d in self.sender_domains for v in sender_variants(d))

    def parse(self, msg) -> OrderRecord:
        raise NotImplementedError

    def _find_image(self, html: str) -> str | None:
        """The first product image that appears before any recommendations."""
        if not html or not self._IMAGE_RE:
            return None
        cut = len(html)
        if self._IMAGE_STOP:
            found = html.lower().find(self._IMAGE_STOP)
            if found != -1:
                cut = found
        m = self._IMAGE_RE.search(html, 0, cut)
        return m.group(0) if m else None

    def _attach_image(self, rec, html):
        """Give the line item its picture — but only when there's exactly one.

        Matching several images to several items needs DOM proximity, and a
        product labelled with a different product's photo is worse than no
        photo, especially on a card that gets posted publicly.
        """
        if len(rec.items) != 1:
            return
        url = self._find_image(html)
        if url:
            rec.items[0].image_url = url


_FWD_SUBJECT_RE = re.compile(r"^\s*(?:fwd?|fw)\s*:\s*", re.IGNORECASE)
_FWD_FROM_RE = re.compile(r"(?mi)^\s*\*?From:\*?\s*(.+?)\s*$")
_FWD_SUBJ_LINE_RE = re.compile(r"(?mi)^\s*\*?Subject:\*?\s*(.+?)\s*$")


def is_forward(msg) -> bool:
    return bool(_FWD_SUBJECT_RE.match(_decode_header(msg.get("Subject", "")) or ""))


def unwrap_forward(msg):
    """An order email someone forwarded, as the retailer sent it.

    Orders placed on another account are often forwarded on to this inbox --
    36 BIG W ones since July -- and arrive "From" the forwarder with "Fwd:" on
    the subject, so no parser ever recognised them. The body still holds the
    retailer's original From and Subject lines and the email itself; those
    headers are put back so the right parser reads it. Returns the message
    unchanged when it is not a forward.
    """
    if not is_forward(msg):
        return msg
    plain, html = _get_bodies(msg)
    text = plain or (_html_to_text(html) if html else "")
    marker = re.search(r"(?i)forwarded message|begin forwarded message|original message", text)
    region = text[marker.end():] if marker else text
    fm, sm = _FWD_FROM_RE.search(region), _FWD_SUBJ_LINE_RE.search(region)
    if not fm:
        return msg
    import copy
    out = copy.deepcopy(msg)
    del out["From"]
    out["From"] = fm.group(1).replace("mailto:", "")
    subject = sm.group(1) if sm else _FWD_SUBJECT_RE.sub("", _decode_header(msg.get("Subject", "")))
    del out["Subject"]
    out["Subject"] = subject
    return out


def find_parser(msg):
    msg = unwrap_forward(msg)
    from_addr = _decode_header(msg.get("From", ""))
    subject = _clean(_decode_header(msg.get("Subject", "")))
    for parser in PARSER_REGISTRY:
        if parser.matches(from_addr, subject):
            return parser
    return None


def parse_order_email(msg):
    """Parse an email Message into an OrderRecord, or None if no parser matches."""
    msg = unwrap_forward(msg)
    parser = find_parser(msg)
    if parser is None:
        return None
    return parser.parse(msg)


# ── Amazon AU ─────────────────────────────────────────────────────────────────

@register
class AmazonParser(BaseRetailerParser):
    merchant = "Amazon"
    sender_domains = ("amazon.com.au", "amazon.com")

    _ORDER_RE = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
    # Plain-text line-item block:  "* <name>\n  Quantity: <n>\n  <price> AUD"
    # (price may be whole dollars — cancellations show "100 AUD", no decimals)
    _ITEM_RE = re.compile(
        r"^\*\s*(?P<name>.+?)\s*\n"
        r"\s*Quantity:\s*(?P<qty>\d+)\s*\n"
        r"\s*(?P<price>[\d,]+(?:\.\d{2})?)\s*(?P<currency>[A-Z]{3})",
        re.MULTILINE,
    )
    # Supplier cancellations carry no item block — the name is free text between
    # "for the following item(s):" and the apology sentence.
    _CANCELLED_ITEM_RE = re.compile(
        r"for the following item\(s\):\s*(.+?)\s*We(?:'|’| a)re unable",
        re.IGNORECASE | re.DOTALL,
    )
    _CANCEL_BODY_RE = re.compile(
        r"had to cancel|(?:was|were|been)\s+cancelled|cancelled successfully",
        re.IGNORECASE,
    )
    _TOTAL_RE = re.compile(r"^\s*Total\s*\n\s*([\d,]+\.\d{2})\s*([A-Z]{3})", re.MULTILINE)
    _HTML_ITEM_RE = re.compile(
        r"^(?P<name>[^\n$]{4,}?)\s*\n\s*Quantity:\s*(?P<qty>\d+)\s*\n\s*\$\s*\n?\s*(?P<dollars>[\d,]+)"
        r"(?:\s*\n\s*(?P<cents>\d{2})\b)?", re.MULTILINE)
    _ARRIVING_RE = re.compile(r"\bArriving\s+([A-Za-z]+)", re.IGNORECASE)
    _TRACK_URL_RE = re.compile(r"https://www\.amazon\.com(?:\.au)?/progress-tracker/\S+")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, _ = _get_bodies(msg)   # Amazon's plain-text part carries everything we need
        text = _clean(plain)

        try:
            email_date = parsedate_to_datetime(msg.get("Date", "")).date()
        except Exception:
            email_date = None

        # Status from the subject prefix Amazon uses on every notification
        sl = subject.lower()
        if sl.startswith("ordered"):
            rec.status = "confirmed"
        elif sl.startswith("shipped") or sl.startswith("out for delivery"):
            rec.status = "shipped"
        elif sl.startswith("delivered"):
            rec.status = "delivered"
        elif "refund" in sl:
            # "the refund of $ 9.99 for your order D01-..." -- money back.
            rec.status = "refunded"
            body = _clean(_html_to_text(_get_bodies(msg)[1] or "")) or _clean(_get_bodies(msg)[0] or "")
            m = re.search(r"refund of\s*\$\s*([\d,]+\.\d{2})", body, re.I)
            if m:
                rec.refund_amount = float(m.group(1).replace(",", ""))
            m = re.search(r"\b([A-Z0-9]\d{2}-\d{7}-\d{7})\b", body)
            if m:
                rec.order_number = m.group(1)
            return rec
        elif "cancelled" in sl or "canceled" in sl:
            rec.status = "cancelled"
        elif self._CANCEL_BODY_RE.search(text):
            # Generic subjects ("Important Information Regarding Your ... Order")
            # only count as cancellations when the body says so explicitly.
            rec.status = "cancelled"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        # Only a confirmation email evidences the order date; on shipped/delivered
        # notifications the header date is the ship/delivery date, not the order date.
        if email_date and rec.status == "confirmed":
            rec.order_date = email_date.isoformat()

        for m in self._ITEM_RE.finditer(text):
            rec.items.append(OrderItem(
                name=re.sub(r"\s+", " ", m.group("name")).strip(),
                quantity=int(m.group("qty")),
                unit_price=float(m.group("price").replace(",", "")),
            ))
            rec.currency = m.group("currency")

        if not rec.items and rec.status == "cancelled":
            m = self._CANCELLED_ITEM_RE.search(text)
            if m:
                rec.items.append(OrderItem(name=re.sub(r"\s+", " ", m.group(1)).strip()))

        _, html = _get_bodies(msg)
        htext = _clean(_html_to_text(html)) if html else ""
        if not rec.items and rec.status != "cancelled" and htext:
            # The HTML-only emails print the price in pieces: "$", "49", "50".
            for m in self._HTML_ITEM_RE.finditer(htext):
                cents = m.group("cents") or "00"
                rec.items.append(OrderItem(
                    name=re.sub(r"\s+", " ", m.group("name")).strip().rstrip(".…").strip(),
                    quantity=int(m.group("qty")),
                    unit_price=float(f"{m.group('dollars').replace(',', '')}.{cents}")))
        if not rec.items and rec.status in ("confirmed", "shipped", "delivered"):
            # Only the subject names the product: 'Shipped: "Monster Energy
            # Drink..."'. Cut short, but enough to know what the order is.
            m = re.search(r"[\"“‘'](.+?)[\"”’']", subject)
            if m:
                name = m.group(1).rstrip(".…").strip()
                qm = re.search(r"\bx\s*(\d+)\b", subject) or re.search(r":\s*\u2066?(\d+)\u2069?\s*[\"“‘]", subject)
                if name:
                    rec.items.append(OrderItem(name=name, quantity=int(qm.group(1)) if qm else 1))

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))
            rec.currency = m.group(2)
        elif htext:
            m = re.search(r"(?m)^\s*Total\s*\n\s*\$\s*([\d,]+\.\d{2})", htext)
            if m:
                rec.total = float(m.group(1).replace(",", ""))

        m = self._ARRIVING_RE.search(text)
        if m and email_date:
            resolved = _resolve_relative_day(m.group(1), email_date)
            if resolved:
                rec.estimated_delivery = resolved.isoformat()

        m = self._TRACK_URL_RE.search(text)
        if m:
            rec.tracking_url = m.group(0)

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.status and "payment declined" not in sl:
            # A declined card is Amazon chasing payment, not a change to the
            # order; the cancellation that follows is the one that counts.
            rec.flag("could not determine status")

        return rec


# ── Target AU ─────────────────────────────────────────────────────────────────

@register
class TargetParser(BaseRetailerParser):
    merchant = "Target"
    sender_domains = ("targetnewsletter.com.au", "target.com.au")

    _ORDER_RE  = re.compile(r"Your Order#:\s*(\d{6,})")
    _PLACED_RE = re.compile(r"Order Placed:\s*(\d{1,2})/(\d{1,2})/(\d{4})")   # DD/MM/YYYY (AU)
    _SKU_RE    = re.compile(r"Item Code:\s*([A-Z0-9]{4,})")
    _PRICE_RE  = re.compile(r"Unit Price:\s*\$([\d,]+\.\d{2})")
    _QTY_RE    = re.compile(r"Qty:\s*(\d+)")
    _TOTAL_RE  = re.compile(r"Order Total\s*\n\s*\$?([\d,]+\.\d{2})")
    # Mixed case — Couriers Please consignments look like "PPAa00A0A0aaa"
    _TRACK_RE  = re.compile(r"Tracking ID:\s*([A-Za-z0-9]{6,})")
    # "Estimate delivery time: Friday, 10 July" — weekday optional, year absent
    _ETA_RE    = re.compile(
        r"Estimate[d]? delivery time:\s*(?:[A-Za-z]+day,?\s*)?(\d{1,2})\s+([A-Za-z]{3,9})",
        re.IGNORECASE,
    )
    # Lines that can never be a product name when walking back from "Item Code:"
    _NOT_NAME_RE = re.compile(
        r"^(?:\$|Qty:|Unit Price:|Item Code:|Order|Date Shipped|Tracking|Status:"
        r"|Estimate|Delivery|GST:|Receipt|Australia$|.*Shop Now)",
        re.IGNORECASE,
    )

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        # Target's shipped email has no plain-text part — always parse the HTML
        text = _clean(_html_to_text(html)) if html else _clean(plain)

        try:
            email_date = parsedate_to_datetime(msg.get("Date", "")).date()
        except Exception:
            email_date = None

        sl = subject.lower()
        if "confirmed" in sl or "awaiting review" in sl:
            # "Awaiting review" is Target's fraud check: placed, not yet accepted.
            rec.status = "confirmed"
        elif "shipped" in sl or "on its way" in sl or "now complete" in sl:
            # "Your order is now complete" is Target finishing ITS part -- it
            # carries the ship date, an ETA a week out and the tracking ID. The
            # parcel has not arrived; the courier says when it does.
            rec.status = "shipped"
        elif "cancel" in sl or "could not be processed" in sl:
            # A rejected order: payment is refunded and nothing ships.
            rec.status = "cancelled"

        m = self._ORDER_RE.search(text) or re.search(r"Order\s*#\s*(\d{6,})", text)
        if m:
            rec.order_number = m.group(1)

        # Target repeats the labelled order date on every email — always safe to take
        m = self._PLACED_RE.search(text)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            rec.order_date = f"{y:04d}-{mo:02d}-{d:02d}"

        rec.items = self._extract_items(text)

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        if "Delivery Information" in text:
            rec.delivery_method = "delivery"

        m = self._TRACK_RE.search(text)
        if m:
            rec.tracking_number = m.group(1)
            rec.carrier, rec.tracking_url = _carrier_for(m.group(1))

        m = self._ETA_RE.search(text)
        if m and email_date:
            month = _MONTHS.get(m.group(2)[:3].lower())
            if month:
                rec.estimated_delivery = f"{email_date.year:04d}-{month:02d}-{int(m.group(1)):02d}"

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.status:
            rec.flag("could not determine status")

        return rec

    def _extract_items(self, text: str) -> list:
        """One item per 'Item Code:' block; the name is the nearest preceding
        substantial line, price/qty come from the lines that follow."""
        lines = [ln.replace("\xa0", " ").strip() for ln in text.split("\n")]
        items = []
        for i, ln in enumerate(lines):
            sku_m = self._SKU_RE.search(ln)
            if not sku_m:
                continue
            name = None
            for j in range(i - 1, max(i - 12, -1), -1):
                cand = re.sub(r"\s+", " ", lines[j]).strip()
                if len(cand) >= 8 and not self._NOT_NAME_RE.match(cand):
                    name = cand
                    break
            block_end = next(
                (k for k in range(i + 1, len(lines)) if self._SKU_RE.search(lines[k])),
                len(lines),
            )
            block = "\n".join(lines[i:block_end])
            price_m = self._PRICE_RE.search(block)
            qty_m = self._QTY_RE.search(block)
            if name:
                items.append(OrderItem(
                    name=name,
                    sku=sku_m.group(1),
                    quantity=int(qty_m.group(1)) if qty_m else 1,
                    unit_price=float(price_m.group(1).replace(",", "")) if price_m else None,
                ))
        return items


# ── Kmart AU ──────────────────────────────────────────────────────────────────

@register
class KmartParser(BaseRetailerParser):
    merchant = "Kmart"
    sender_domains = ("orders.kmart.com.au", "kmart.com.au")

    _ORDER_RE   = re.compile(r"#?(\d{9})\b")
    _DATE_RE    = re.compile(r"Order date\s*[\r\n]+\s*(\d{2})/(\d{2})/(\d{4})")
    _RELEASE_RE = re.compile(r"Release date:\s*(\d{4}-\d{2}-\d{2})")
    # Order total. html_to_text wraps bolded cells in asterisks, and the label
    # and value land on separate lines, hence the tolerant separator.
    _TOTAL_RE    = re.compile(r"Order Total[^$\n]*[\s*]*\$\s*([\d,]+\.\d{2})", re.IGNORECASE)
    _SUBTOTAL_RE = re.compile(r"Subtotal\D{0,20}?\$\s*([\d,]+\.\d{2})", re.IGNORECASE)
    # Invoice item cell 0 is "<name> #<sku>"; cells 1-3 are qty, unit*, total.
    _CELL_ITEM_RE = re.compile(r"^(.*?)\s*#(\d{6,9})$")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        # Some fields (order date) live in the plain text, others (release date,
        # item table) only in the HTML — scan both.
        text = _clean(plain) + "\n" + (_clean(_html_to_text(html)) if html else "")

        # The plain part wraps every figure in asterisks; the HTML's text does not.
        htext = _clean(_html_to_text(html)) if html else _clean(plain)

        sl = subject.lower()
        if "refund" in sl:
            # Money back for what a cancellation already took off the order.
            rec.status = "refunded"
            m = re.search(r"(?m)^\s*Total\s*\n\s*\$\s*([\d,]+\.\d{2})", htext)
            if m:
                rec.refund_amount = float(m.group(1).replace(",", ""))
        elif "cancel" in sl or "unavailable" in sl:
            rec.status = "cancelled"
        elif "shipped" in sl or "on its way" in sl or "on the way" in sl:
            rec.status = "shipped"
            m = re.search(r"(?m)^\s*Shipped\s*\n\s*([A-Za-z0-9]{8,20})\s*$", htext)
            if m:
                rec.tracking_number = m.group(1)
                # Kmart's parcels go through Shippit, whose codes ("PPaaAa0AAAA0B")
                # look like a Couriers Please number but are tracked on Shippit.
                rec.carrier = "Shippit"
                rec.tracking_url = f"https://app.shippit.com/tracking/{m.group(1)}"
        else:                       # received / confirmed / invoice
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._DATE_RE.search(text)
        if m:
            rec.order_date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

        m = self._RELEASE_RE.search(text)
        if m:
            rec.estimated_delivery = m.group(1)

        # "Order Total (Incl. GST)" is the amount charged; Subtotal is the
        # fallback for emails that omit it (delivery is free, so they match).
        m = self._TOTAL_RE.search(text) or self._SUBTOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        if html:
            rec.items = self._extract_items(html)
        if not rec.items:
            rec.items = self._extract_listed(htext)
        if rec.status == "refunded":
            rec.items = []      # the cancellation email already took them off

        if not rec.order_number:
            rec.flag("no order number found")
        return rec

    # The shipped / cancelled / refunded emails list lines as
    #     Short Extended Sleeve V-Neck T-shirt
    #     #73509400
    #     Quantity : 1
    #     $3.00
    _LISTED_RE = re.compile(
        r"(?m)^\s*(?P<name>[^\n#$]{6,}?)\s*\n\s*#(?P<sku>\d{6,9})\s*\n\s*Quantity\s*:\s*(?P<qty>\d+)"
        r"\s*\n\s*\$\s*(?P<price>[\d,]+\.\d{2})")

    def _extract_listed(self, text: str) -> list:
        # The figure under "Quantity : 3" is the LINE total ($195.00 for three
        # $65 binders), not the unit price -- read as one, it costed every unit
        # at three times what it cost.
        out = []
        for m in self._LISTED_RE.finditer(text):
            qty = int(m.group("qty")) or 1
            line = float(m.group("price").replace(",", ""))
            out.append(OrderItem(name=_clean(m.group("name")), sku=m.group("sku"),
                                 quantity=qty, unit_price=round(line / qty, 2)))
        return out

    def _extract_items(self, html: str) -> list:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        items = []
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if len(cells) != 4:
                continue
            texts = [_clean(re.sub(r"\s+", " ", c.get_text(" ", strip=True))) for c in cells]
            m = self._CELL_ITEM_RE.match(texts[0])
            if not m:
                continue
            name, sku = m.group(1).strip(), m.group(2)
            qty_m = re.match(r"(\d+)$", texts[1])
            price_m = re.search(r"\$([\d,]+\.\d{2})", texts[2])
            items.append(OrderItem(
                name=name,
                sku=sku,
                quantity=int(qty_m.group(1)) if qty_m else 1,
                unit_price=float(price_m.group(1).replace(",", "")) if price_m else None,
            ))
        return items


# ── BIG W ─────────────────────────────────────────────────────────────────────

@register
class BigWParser(BaseRetailerParser):
    merchant = "BigW"
    sender_domains = ("bigw.com.au",)

    _ORDER_RE   = re.compile(r"\b(AUBW\d{6,})\b")
    _DATE_RE    = re.compile(r"\b(\d{1,2})\s+([A-Z][a-z]{2})[a-z]*\s+(\d{4})")   # 27 Aug 2025
    _RELEASE_RE = re.compile(r"Release Date:\s*(\d{2})\.(\d{2})\.(\d{4})")        # 10.10.2025
    # "Order total:" with its colon is the figure; the bare "Order total"
    # heading sits above "Items Subtotal: $0.00" and read that instead.
    _TOTAL_RE   = re.compile(r"Order total:\s*\$([\d,]+\.\d{2})|Order total[^$]*\$([\d,]+\.\d{2})")
    _CANCEL_TOTAL_RE = re.compile(r"\bTotal:\s*\$?([\d,]+\.\d{2})")
    _SHIPPIT_RE = re.compile(r"app\.shippit\.com/tracking/([A-Za-z0-9]+)")
    _AWSTRACK_RE = re.compile(r"awstrack\.me/L0/(.+?)/\d+/")
    # In the current template the product code is only in the URL:
    # /product/pokemon-tcg-30th-celebration-elite-trainer-box/p/6087705/
    _SKU_IN_URL_RE = re.compile(r"/p/(\d{4,9})(?:/|$)")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        _, html = _get_bodies(msg)          # BIG W emails are HTML-only
        text = _clean(_html_to_text(html)) if html else ""

        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif ("on its way" in sl or "shipped" in sl or "on the way" in sl
              or "delivered today" in sl or "awaiting collection" in sl):
            # Shippit's notices for BIG W: in transit, out for delivery, or
            # waiting at a pickup point. None of them is in hand yet.
            rec.status = "shipped"
        elif "has been delivered" in sl:
            rec.status = "delivered"
        else:                               # "received" / confirmation
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)
        elif html and rec.status in ("shipped", "delivered"):
            # Shippit's own notices name only the parcel. Its tracking code is
            # the one the "on its way (AUBW...)" email recorded, which is how
            # the importer finds the order.
            slug = re.search(r"shippit\.com/tracking/([A-Za-z0-9]{8,})", html)
            if slug:
                rec.tracking_number, rec.carrier = slug.group(1), "Shippit"
                rec.tracking_url = f"https://app.shippit.com/tracking/{slug.group(1)}"

        m = self._DATE_RE.search(text)
        if m:
            month = _MONTHS.get(m.group(2).lower())
            if month:
                rec.order_date = f"{m.group(3)}-{month:02d}-{int(m.group(1)):02d}"

        m = self._RELEASE_RE.search(text)
        if m:
            rec.estimated_delivery = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

        m = self._TOTAL_RE.search(text) or self._CANCEL_TOTAL_RE.search(text)
        if m:
            rec.total = float(next(g for g in m.groups() if g).replace(",", ""))

        if html:
            rec.items = self._extract_items(html)
            if rec.status == "shipped":
                self._extract_shippit(html, rec)

        if not rec.order_number:
            rec.flag("no order number found")
        return rec

    def _extract_items(self, html: str) -> list:
        """BIG W has two templates in the wild, so both readers run.

        The older one lays each item out as a table row of four-plus cells with
        the product code in the first. The current one uses two cells, stacks
        the name, price, release date and quantity into one of them, and keeps
        the code only in the product URL. Neither reader finds anything in the
        other's markup, so replacing one with the other just moves which orders
        come through with a total and no line items — a $300 purchase of nothing
        in particular, which cannot be costed per unit and so cannot be sold
        from.

        The fuller result wins: more items first, then more of them priced. A
        reader that half-matches the wrong template loses to the one that
        actually understands it, rather than shadowing it.
        """
        tabular = self._extract_items_tabular(html)
        linked = self._extract_items_linked(html)
        return max((tabular, linked),
                   key=lambda got: (len(got),
                                    sum(1 for i in got if i.unit_price is not None)))

    def _extract_items_linked(self, html: str) -> list:
        """The current template: one product link per item, code in the URL."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        items, seen = [], set()

        for a in soup.find_all("a", href=True):
            href = urllib.parse.unquote(str(a["href"]))
            if "bigw.com.au/product/" not in href:
                continue
            name = _clean(re.sub(r"\s+", " ", a.get_text(" ", strip=True)))
            if not name or len(name) < 4:
                continue

            m = self._SKU_IN_URL_RE.search(href)
            sku = m.group(1) if m else None
            # The same product is linked from both its picture and its title,
            # so dedupe on whichever identity the row actually carries.
            key = sku or name.lower()
            if key in seen:
                continue
            seen.add(key)

            cell = a.find_parent("td") or a.find_parent("tr")
            blob = _clean(re.sub(r"\s+", " ", cell.get_text(" ", strip=True))) if cell else name

            # "$100.00 ... Sub total: $300.00" — the FIRST price is the unit
            # one. Taking the last or the largest would read the line total as
            # the unit price and treble the cost basis on a quantity of three.
            prices = re.findall(r"\$([\d,]+\.\d{2})", blob)
            qty_m = re.search(r"\bQty:?\s*(\d{1,3})\b", blob, re.I)

            # The picture sits in the cell BESIDE the link, so the row is the
            # smallest thing guaranteed to hold both. Worth chasing: the
            # retailer's own photo is the right product by construction.
            row = a.find_parent("tr")
            img = a.find("img") or (cell.find("img") if cell else None) \
                or (row.find("img") if row else None)

            items.append(OrderItem(
                name=name,
                sku=sku,
                quantity=int(qty_m.group(1)) if qty_m else 1,
                unit_price=float(prices[0].replace(",", "")) if prices else None,
                image_url=str(img["src"]) if img and img.get("src") else None,
            ))
        return items

    def _extract_items_tabular(self, html: str) -> list:
        """The older template: a wide table row with the code in the first cell."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        items, seen = [], set()
        for tr in soup.find_all("tr"):
            cells = tr.find_all("td", recursive=False) or tr.find_all("td")
            if len(cells) < 4:
                continue
            texts = [_clean(re.sub(r"\s+", " ", c.get_text(" ", strip=True))) for c in cells]
            code_m = re.search(r"\b(\d{5,7})\b", texts[0])
            if not code_m or code_m.group(1) in seen:
                continue                    # header row / non-item row / nested duplicate
            name = None
            a = tr.find("a", href=True)
            if a and "product" in urllib.parse.unquote(str(a["href"])):
                name = _clean(re.sub(r"\s+", " ", a.get_text(" ", strip=True)))
            if not name and len(texts) > 1 and len(texts[1]) > 3:
                name = texts[1]
            if not name:
                continue
            row_text = " ".join(texts)
            prices = re.findall(r"\$([\d,]+\.\d{2})", row_text)
            qty = next((int(t) for t in texts if re.fullmatch(r"\d{1,3}", t)), 1)
            seen.add(code_m.group(1))
            items.append(OrderItem(
                name=name,
                sku=code_m.group(1),
                quantity=qty,
                unit_price=float(prices[0].replace(",", "")) if prices else None,
            ))
        return items

    def _extract_shippit(self, html: str, rec) -> None:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            real = href
            m = self._AWSTRACK_RE.search(href)   # unwrap the AWS click-tracking redirect
            if m:
                real = urllib.parse.unquote(m.group(1))
            tm = self._SHIPPIT_RE.search(real)
            if tm:
                token = tm.group(1)
                rec.tracking_number = token
                rec.carrier = "Shippit"
                rec.tracking_url = f"https://app.shippit.com/tracking/{token}"
                return


# ── JB Hi-Fi ──────────────────────────────────────────────────────────────────

@register
class JBHifiParser(BaseRetailerParser):
    merchant = "JBHiFi"
    sender_domains = ("order.jbhifi.com.au", "jbhifi.com.au")
    currency = "AUD"
    # JB AU ships via Australia Post; the consignment format resolves the
    # carrier. Overridden per-region — an AusPost pattern would mislabel an
    # NZ consignment rather than simply not matching.
    _TRACKING_RE = re.compile(r"\b(\d{2}[A-Z]{2,4}\d{6,10})\b")

    _ORDER_RE   = re.compile(r"(JB-\d{6,})")
    _PLACED_RE  = re.compile(r"placed on\s*\n\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _RELEASE_RE = re.compile(r"release date:?\s*\n?\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _TOTAL_RE   = re.compile(r"Order total \(inc GST\)\s*\n?\s*\$([\d,]+\.\d{2})", re.IGNORECASE)
    # Product line sits immediately above the "x <qty>" line
    _ITEM_RE    = re.compile(r"\n([^\n$]{6,160}?)\s*\n\s*x\s*(\d+)\b")
    _AUSPOST_RE = re.compile(r"\b(\d{2}[A-Z]{2,4}\d{6,10})\b")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        rec.currency = self.currency
        subject = _clean(_decode_header(msg.get("Subject", "")))
        _, html = _get_bodies(msg)          # JB Hi-Fi emails are HTML-only
        text = _clean(_html_to_text(html)) if html else ""

        sl = subject.lower()
        if "refund" in sl:
            # "Refund for: <item> / Total: $17.98". Money back, which the order
            # matches to the line it covers if the goods never arrived.
            rec.status = "refunded"
            m = re.search(r"Total:\s*\n?\s*\$\s*([\d,]+\.\d{2})", text)
            if m:
                rec.refund_amount = float(m.group(1).replace(",", ""))
        elif "cancel" in sl:
            rec.status = "cancelled"
        elif "on the way" in sl or "on its way" in sl or "shipped" in sl or "dispatched" in sl:
            rec.status = "shipped"
        elif "ticket" in sl or "what do you think" in sl or "rate your" in sl:
            return rec          # a support ticket or a review request: not the order
        else:                               # confirmed / tax invoice
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._PLACED_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.order_date = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._RELEASE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.estimated_delivery = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        # EVERY line item, not just the first (present on the confirmation;
        # invoice/cancel emails have none).
        #
        # JB splits an order across shipments and prints one "x <qty>" block per
        # shipment, so two of the same product arrive as two blocks of "x 1"
        # under a "Shipment #2:" heading rather than one block of "x 2". Reading
        # only the first recorded one controller out of two: both $279.98 orders
        # on 10 Sept 2026 were $134.00 x 1 twice, and the second unit was never
        # tracked. The quantity on the order is the sum of the lines, so finding
        # them all is what makes it right.
        matches = list(self._ITEM_RE.finditer(text)) if rec.status not in ("cancelled", "refunded") else []
        items = []
        for i, im in enumerate(matches):
            name = re.sub(r"\s+", " ", im.group(1)).strip()
            qty = int(im.group(2))
            # Bounded by where the next line starts, so an item printed without
            # a price of its own cannot quietly claim the following item's.
            stop = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            price_m = re.search(r"\$([\d,]+\.\d{2})", text[im.end():stop])
            # JB prints the LINE total beside each item, not the unit price —
            # invisible at qty 1, but a 10-pack recorded $240 as the unit cost.
            line_total = float(price_m.group(1).replace(",", "")) if price_m else None
            items.append(OrderItem(
                name=name,
                quantity=qty,
                unit_price=round(line_total / qty, 2) if line_total and qty else line_total,
            ))
        if items:
            rec.items = items

        # Tracking (shipped): the consignment format resolves carrier + URL.
        if rec.status == "shipped" and self._TRACKING_RE is not None:
            tm = self._TRACKING_RE.search(text)
            if tm:
                rec.tracking_number = tm.group(1)
                rec.carrier, rec.tracking_url = _carrier_for(tm.group(1))

        if not rec.order_number:
            rec.flag("no order number found")
        return rec


# ── JB Hi-Fi NZ ───────────────────────────────────────────────────────────────

@register
class JBHifiNZParser(JBHifiParser):
    """JB Hi-Fi New Zealand.

    Same email template as AU, so all of the parsing is inherited; only the
    things that genuinely differ are overridden. Kept a separate merchant rather
    than folded into JBHiFi because the orders are in NZD — merging them would
    silently add NZ dollars to AUD totals in reports.

    Registered before nothing in particular, but note `jbhifi.co.nz` does not
    contain `jbhifi.com.au`, so the AU parser can never claim these emails.
    """
    merchant = "JBHiFiNZ"
    sender_domains = ("order.jbhifi.co.nz", "jbhifi.co.nz")
    currency = "NZD"
    # NZ ships via NZ Post/CourierPost, whose consignments don't follow the
    # AusPost format — matching on it would attach a wrong carrier and a
    # tracking URL pointing at the wrong country's site.
    _TRACKING_RE = None

    _ORDER_RE = re.compile(r"(JBNZ-\d{6,})")


# ── Premium Bandai AU ─────────────────────────────────────────────────────────

@register
class BandaiParser(BaseRetailerParser):
    """Premium Bandai AU.

    The sender is p-bandai.com (not premiumbandai.com.au or bandai.com.au — a
    guessed domain would have matched nothing), and the plain-text part is a
    clean labelled block, so that's parsed in preference to the HTML.

    Layout:
        [Order NO.]             1000877980
        [Order Date]            16 Jul. 2026
        [Order Details]
        <product name>
          AU$ 13.82 x 1 = AU$ 13.82
        [Order Amount]
            Item Total  : AU$ 13.82
            Shipping    : AU$ 28.00
            Tax         : AU$ 4.18
            Order Total : AU$ 46.00

    Note the multiplication and equals signs are U+00D7 and the FULLWIDTH
    U+FF1D, not ASCII.
    """
    merchant = "Bandai"
    sender_domains = ("p-bandai.com", "premiumbandai.com.au", "bandai.com.au")

    _ORDER_RE = re.compile(r"\[?Order NO\.?\]?\s*[:\s]\s*(\d{6,})", re.IGNORECASE)
    _DATE_RE  = re.compile(r"\[?Order Date\]?\s*[:\s]\s*(\d{1,2})\s+([A-Za-z]{3})\.?\s+(\d{4})",
                           re.IGNORECASE)
    _TOTAL_RE = re.compile(r"Order Total\s*[:\s]\s*[A-Z]{0,3}\$\s*([\d,]+\.\d{2})",
                           re.IGNORECASE)
    _SHIPPING_RE = re.compile(r"Shipping\s*[:\s]\s*[A-Z]{0,3}\$\s*([\d,]+\.\d{2})",
                              re.IGNORECASE)
    # "AU$ 13.82 x 1 = AU$ 13.82" — unit price, quantity, line total.
    _PRICE_LINE_RE = re.compile(
        r"[A-Z]{0,3}\$\s*([\d,]+\.\d{2})\s*[×x*]\s*(\d+)\s*[＝=]\s*[A-Z]{0,3}\$\s*([\d,]+\.\d{2})"
    )

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        # The plain part is a clean labelled block; the HTML is deeply nested
        # tables. Prefer plain, fall back to flattened HTML.
        text = _clean(plain) or (_clean(_html_to_text(html)) if html else "")

        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "ship" in sl or "dispatch" in sl:
            rec.status = "shipped"
        elif "order confirmation" in sl or "confirmed" in sl:
            rec.status = "confirmed"
        else:
            rec.flag(f"unrecognised Bandai subject: {subject[:80]}")

        m = self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._DATE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.order_date = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        # Order Total is what was actually charged (item + shipping + tax), so
        # it is the landed cost — Item Total alone would understate it.
        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        rec.items = self._extract_items(text)

        # Flag rather than silently accept a half-parsed order.
        if not rec.order_number:
            rec.flag("no Bandai order number found")
        if rec.status and rec.status != "cancelled":
            if rec.total is None:
                rec.flag("no order total found")
            if not rec.items:
                rec.flag("no line items found")
        return rec

    def _extract_items(self, text: str) -> list:
        """Each item is a name line followed by its 'unit x qty = total' line."""
        lines = [ln.strip() for ln in (text or "").splitlines()]
        items = []
        for i, line in enumerate(lines):
            m = self._PRICE_LINE_RE.search(line)
            if not m:
                continue
            # Walk back to the nearest non-empty line that isn't a label or
            # another price — that's the product name.
            name = ""
            for prev in reversed(lines[max(0, i - 6):i]):
                if not prev or prev.startswith("[") or self._PRICE_LINE_RE.search(prev):
                    continue
                name = prev
                break
            if not name:
                continue
            items.append(OrderItem(
                name=re.sub(r"\s+", " ", name).strip(),
                quantity=int(m.group(2)),
                unit_price=float(m.group(1).replace(",", "")),
            ))
        return items


# ── EB Games AU ───────────────────────────────────────────────────────────────


@register
class EbGamesParser(BaseRetailerParser):
    merchant = "EB Games"
    sender_domains = ("ebgames.com.au", "ebworld.com.au")

    _ORDER_RE   = re.compile(r"\b(EB\d{6,})\b", re.IGNORECASE)
    _PLACED_RE  = re.compile(r"placed on\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _RELEASE_RE = re.compile(r"release date:?\s*(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})", re.IGNORECASE)
    _TOTAL_RE   = re.compile(r"Order total \(inc GST\)\s*\$([\d,]+\.\d{2})", re.IGNORECASE)
    _ITEM_RE    = re.compile(r"\n([^\n$]{6,160}?)\s*\n\s*x\s*(\d+)\b")
    _EACH_RE    = re.compile(r"\$([\d,]+\.\d{2})\s*each", re.IGNORECASE)

    # The current emails (2026) name the order only in their "View Order" link,
    # carry no prices at all, and put the quantity BEFORE the product:
    #     x 24 / One Piece - TCG - [OP-19] Booster
    # The account's own invoice is where the money is -- the account sync reads
    # it -- so all an email has to get right is which order, what, how many.
    _INVOICE_ID_RE = re.compile(r"\b(10[0-9A-F]{14}-[A-Z])\b")
    _QTY_FIRST_RE = re.compile(r"(?m)^\s*x\s*(\d+)\s*$")
    _NOT_STOCK_RE = re.compile(r"^\s*GWP\b|EB World PLUS|Digital Download|Donation|Gift ?Card", re.I)
    _WHEN_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})")

    def parse(self, msg) -> OrderRecord:
        subject = _clean(_decode_header(msg.get("Subject", "")))
        text, html = _get_bodies(msg)
        flat = _html_to_text(html) if html else (text or "")
        ids = sorted(set(self._INVOICE_ID_RE.findall(html or "")) | set(self._INVOICE_ID_RE.findall(flat)))
        if ids:
            return self._parse_current(subject, flat, ids)
        return self._parse_legacy(msg, subject, text, html)

    def _parse_current(self, subject, flat, ids):
        rec = OrderRecord(merchant=self.merchant)
        sl, tl = subject.lower(), flat.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "ready" in sl and "collect" in sl:
            # At the store, not yet in hand: on its way, as far as stock goes.
            rec.status = "shipped"
            rec.delivery_method = "pickup"
        elif "shipped" in sl or "on its way" in sl or "dispatched" in sl:
            rec.status = "shipped"
        else:
            rec.status = "confirmed"
        rec.is_preorder = "balance of your preorder" in tl or "preorder" in sl
        if len(ids) > 1:
            # One email, two orders (a delivery and a Click & Collect), and the
            # lines are not marked with which is which. Guessing would put
            # stock on the wrong order; the account sync reads each invoice.
            rec.flag("email covers several orders; left to the EB Games account sync")
            return rec
        rec.order_number = ids[0]
        if "click & collect" in tl or "in store pickup" in tl:
            rec.delivery_method = "pickup"
        elif "standard delivery" in tl or "express delivery" in tl:
            rec.delivery_method = "delivery"
        lines = [l.strip() for l in flat.splitlines() if l.strip()]
        for i, line in enumerate(lines):
            m = self._QTY_FIRST_RE.match(line)
            if not m or i + 1 >= len(lines):
                continue
            name = re.sub(r"\s+", " ", lines[i + 1]).strip()
            if self._NOT_STOCK_RE.search(name) or name.lower() in ("view order", "view store"):
                continue
            rec.items.append(OrderItem(name=name, quantity=int(m.group(1))))
        if "when" in tl:
            after = flat[tl.find("when"):]
            w = self._WHEN_RE.search(after[:400])
            if w and _MONTHS.get(w.group(2).lower()):
                rec.estimated_delivery = f"{w.group(3)}-{_MONTHS[w.group(2).lower()]:02d}-{int(w.group(1)):02d}"
        if not rec.items and rec.status == "confirmed":
            # A membership or a download: an order, but nothing on it is stock.
            rec.order_number = None
        return rec

    def _parse_legacy(self, msg, subject, text, html):
        rec = OrderRecord(merchant=self.merchant)
        if not text and html:
            text = _clean(_html_to_text(html))

        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "shipped" in sl or "dispatched" in sl or "on its way" in sl:
            rec.status = "shipped"
        else:
            rec.status = "confirmed"

        # Pre-order emails carry a release date; that's what makes it a preorder.
        rec.is_preorder = bool(self._RELEASE_RE.search(text)) or "pre-order" in sl or "preorder" in sl

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._PLACED_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.order_date = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._RELEASE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2).lower())
            if mo:
                rec.estimated_delivery = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        im = self._ITEM_RE.search(text)
        if im and rec.status != "cancelled":
            name = re.sub(r"\s+", " ", im.group(1)).strip()
            each = self._EACH_RE.search(text[im.end():])
            rec.items = [OrderItem(
                name=name,
                quantity=int(im.group(2)),
                unit_price=float(each.group(1).replace(",", "")) if each else None,
            )]

        if not rec.order_number:
            rec.flag("no order number found")
        return rec


# ── Toymate AU ────────────────────────────────────────────────────────────────

@register
class ToymateParser(BaseRetailerParser):
    """Toymate confirmations are a single HTML table.

    Worth having for pre-orders specifically: the item cell carries an
    "Expected release date", which is the arrival date Presales works off — and
    is the only place it appears, since the order and the release can be months
    apart.
    """
    merchant = "Toymate"
    sender_domains = ("toymate.com.au",)

    _ORDER_RE   = re.compile(r"Order\s*#?\s*(\d{5,})", re.IGNORECASE)
    _RELEASE_RE = re.compile(
        r"Expected release date is\s*(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\s+(\d{4})",
        re.IGNORECASE)
    # "Grand total: $667.71" is what was charged, postage included — that's the
    # landed cost. Subtotal is the fallback when postage was free.
    _TOTAL_RE    = re.compile(r"Grand total:?\s*\$?\s*([\d,]+\.\d{2})", re.IGNORECASE)
    _SUBTOTAL_RE = re.compile(r"Subtotal:?\s*\$?\s*([\d,]+\.\d{2})", re.IGNORECASE)
    # Item cell: "<name> <sku> [Expected release date is ...] $<unit price>"
    _ITEM_CELL_RE = re.compile(
        r"^(?P<name>.+?)\s+(?P<sku>\d{6,})"
        r"(?:\s+Expected release date is.*?)?"
        r"\s+\$(?P<price>[\d,]+\.\d{2})\s*$",
        re.IGNORECASE | re.DOTALL)
    _QTY_RE = re.compile(r"^Qty:?\s*(\d+)$", re.IGNORECASE)
    _IMAGE_RE = re.compile(r"https://cdn\d*\.bigcommerce\.com/[^\"'\s>]*?/products/[^\"'\s>]+")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = _clean(plain) + "\n" + (_clean(_html_to_text(html)) if html else "")

        sl = subject.lower()
        if "cancel" in sl or "refund" in sl:
            rec.status = "cancelled"
        elif "shipped" in sl or "on its way" in sl or "dispatch" in sl:
            rec.status = "shipped"
        else:
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._RELEASE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(2)[:3].lower())
            if mo:
                rec.estimated_delivery = f"{m.group(3)}-{mo:02d}-{int(m.group(1)):02d}"
                rec.is_preorder = True

        m = self._TOTAL_RE.search(text) or self._SUBTOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        if html:
            rec.items = self._extract_items(html)
            self._attach_image(rec, html)

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.items:
            rec.flag("no line items found")
        return rec

    def _extract_items(self, html: str) -> list:
        """The item row is the one with exactly three cells: description,
        "Qty: n", line total. The outer tables repeat the whole email in a
        single cell, so anything wider is a wrapper, not a line item."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")
        items = []
        for tr in soup.find_all("tr"):
            cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True))
                     for c in tr.find_all(["td", "th"])]
            cells = [c for c in cells if c]
            if len(cells) != 3:
                continue
            qty_m = self._QTY_RE.match(cells[1])
            if not qty_m:
                continue
            item_m = self._ITEM_CELL_RE.match(cells[0])
            if not item_m:
                continue
            items.append(OrderItem(
                name=_clean(item_m.group("name")),
                sku=item_m.group("sku"),
                quantity=int(qty_m.group(1)),
                unit_price=float(item_m.group("price").replace(",", "")),
            ))
        return items


# ── Nike AU ───────────────────────────────────────────────────────────────────

@register
class NikeParser(BaseRetailerParser):
    """Nike order confirmations.

    The item block is a run of single-cell table rows rather than a proper
    table, so this reads the rendered text: name, an optional subtitle, the
    size, then the price. `Size:` is the anchor — it's the one line that only
    ever appears inside an item.

    Size is folded into the product name on purpose. A 9.5 and an 11 of the
    same shoe are different products to a reseller: different buyers, different
    resale value. Left off, they'd merge into one inventory row and average
    their cost together.
    """
    merchant = "Nike"
    sender_domains = ("nike.com", "notifications.nike.com")

    _ORDER_RE  = re.compile(r"Order\s*no\.?:?\s*([A-Z0-9]{8,})", re.IGNORECASE)
    _DATE_RE   = re.compile(r"Order date\s*\n\s*(\d{2})/(\d{2})/(\d{4})", re.IGNORECASE)
    _ARRIVE_RE = re.compile(r"Estimated Arrival:\s*(\d{2})/(\d{2})/(\d{4})", re.IGNORECASE)
    # "Total:" is the charged amount; Subtotal is the fallback when it's absent.
    _TOTAL_RE    = re.compile(r"Total:\s*\n?\s*\$\s*([\d,]+\.\d{2})", re.IGNORECASE)
    _SUBTOTAL_RE = re.compile(r"Subtotal\s*\n?\s*\$\s*([\d,]+\.\d{2})", re.IGNORECASE)
    _ITEM_RE = re.compile(
        r"^(?P<name>[^\n$]+?)\s*\n"
        r"(?:(?P<sub>[^\n$]+?)\s*\n)?"
        r"Size:\s*(?P<size>[^\n]+?)\s*\n"
        r"\$\s*(?P<price>[\d,]+\.\d{2})",
        re.MULTILINE)
    # Nike's product renders are on static.nike.com; the card logos and the
    # open-tracking pixel sit on other hosts, so the host alone is enough.
    _IMAGE_RE = re.compile(r"https://static\.nike\.com/a/images/[^\"'\s>]+")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = _clean(plain) + "\n" + (_clean(_html_to_text(html)) if html else "")
        # Nike pads its markup with zero-width joiners, which otherwise land in
        # the middle of product names.
        text = text.replace("\u200c", "").replace("\u00a0", " ")

        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "refund" in sl:
            rec.status = "refunded"
        elif "delivery confirmed" in sl or "delivered" in sl:
            # "Delivery confirmed" is the parcel arriving -- reading it as a
            # dispatch left every pair of shoes in transit for good.
            rec.status = "delivered"
        elif ("shipped" in sl or "on its way" in sl or "on the way" in sl
              or "dispatch" in sl or "out for delivery" in sl):
            rec.status = "shipped"
        else:
            rec.status = "confirmed"

        m = self._ORDER_RE.search(text) or self._ORDER_RE.search(subject)
        if m:
            rec.order_number = m.group(1)
        else:
            # The shipping emails name the order only inside their markup.
            m = re.search(r"\b(C0\d{10})\b", html or "")
            if m:
                rec.order_number = m.group(1)

        m = self._DATE_RE.search(text)
        if m:
            rec.order_date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

        m = self._ARRIVE_RE.search(text)
        if m:
            rec.estimated_delivery = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"

        m = self._TOTAL_RE.search(text) or self._SUBTOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))

        rec.items = self._extract_items(text)
        self._attach_image(rec, html)

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.items and rec.status == "confirmed" and "payment details" not in sl:
            # Only the confirmation lists what was bought, with prices; the
            # shipping and delivery emails are status updates to that order.
            rec.flag("no line items found")
        return rec

    def _extract_items(self, text: str) -> list:
        items = []
        for m in self._ITEM_RE.finditer(text):
            name = _clean(m.group("name"))
            size = _clean(m.group("size"))
            if not name or name.lower().startswith(("estimated arrival", "order no")):
                continue
            if size:
                name = f"{name} (Size {size})"
            items.append(OrderItem(
                name=name,
                sku=None,
                quantity=1,          # Nike's confirmation doesn't state one
                unit_price=float(m.group("price").replace(",", "")),
            ))
        return items


# ── Mattel Creations ──────────────────────────────────────────────────────────

@register
class MattelCreationsParser(BaseRetailerParser):
    """Mattel Creations (Hot Wheels RLC and friends) order confirmations.

    The plain-text part is cleaner than the HTML here, so this reads that.

    The trap is the "You May Also Like" block at the bottom: four or five other
    products, each a link with a name, sitting in the same document. Items are
    matched on the `Item # / Quantity: / Price:` run instead, which only ever
    appears in something actually bought.

    Prices carry an explicit currency code. Mattel bills Australian customers in
    AUD but the store is American, so the code is read rather than assumed —
    a USD order needs the FX conversion, and silently treating it as AUD would
    understate the cost by a third.
    """
    merchant = "Mattel Creations"
    sender_domains = ("mattel.com", "send.mattel.com", "creations.mattel.com")

    _ORDER_RE = re.compile(r"Order\s*#\s*([A-Z0-9]{6,})", re.IGNORECASE)
    _DATE_RE  = re.compile(r"^([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})\s*$", re.MULTILINE)
    _TOTAL_RE = re.compile(
        r"Order Total\s*\n+\s*([A-Z]{3})?\s*\$?\s*([\d,]+\.\d{2})", re.IGNORECASE)
    _TOTAL_FALLBACK_RE = re.compile(
        r"^Total\s*\n+\s*([A-Z]{3})?\s*\$?\s*([\d,]+\.\d{2})", re.IGNORECASE | re.MULTILINE)
    _SHIPPING_RE = re.compile(
        r"Shipping:[^\n]*\n+\s*([A-Z]{3})?\s*\$?\s*([\d,]+\.\d{2})", re.IGNORECASE)
    # The recommendations use the same Shopify CDN, so the host can't separate
    # them — _IMAGE_STOP does, since the ordered item appears first in the page.
    _IMAGE_RE = re.compile(r"https://cdn\.shopify\.com/s/files/[^\"'\s>]+")
    # The name repeats — once as link text, once plain. The plain one sits
    # directly above "Item #", so anchoring there avoids the markdown.
    _ITEM_RE = re.compile(
        r"^(?P<name>[^\n\[\]]+?)\s*\n+"
        r"Item\s*#\s*(?P<sku>\S+)\s*\n+"
        r"Quantity:\s*(?P<qty>\d+)\s*\n+"
        r"Price:\s*(?P<cur>[A-Z]{3})?\s*\$?\s*(?P<price>[\d,]+\.\d{2})",
        re.MULTILINE)

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = (plain or "") or (_html_to_text(html) if html else "")
        text = text.replace("\u200c", "").replace("\u00a0", " ")

        flat = text + "\n" + (_html_to_text(html).replace("\u00a0", " ") if html else "")
        sl = subject.lower()
        if "refund" in sl:
            # "Total Amount Refunded AUD 92.00" -- often part of the order (the
            # cars, not the membership), so it is money, and the lines it
            # covers are worked out against the order (database).
            rec.status = "refunded"
            m = re.search(r"Total Amount Refunded\s*\n?\s*(?:[A-Z]{3})?\s*\$?\s*([\d,]+\.\d{2})", flat, re.I)
            if m:
                rec.refund_amount = float(m.group(1).replace(",", ""))
        elif "cancel" in sl:
            rec.status = "cancelled"
        elif ("shipped" in sl or "on its way" in sl or "on the way" in sl
              or "shipping update" in sl):
            # "Shipping update for order X" is the dispatch: it carries the
            # Global-e tracking number and the items in the parcel.
            rec.status = "shipped"
            m = re.search(r"(?:(Global-e|Australia Post|DHL|FedEx|UPS|StarTrack)\s+)?tracking number:\s*\n?\s*([A-Z0-9]{8,30})", flat, re.I)
            if m:
                rec.tracking_number = m.group(2)
                rec.carrier = m.group(1) or _carrier_for(m.group(2))[0]
        elif "delay" in sl or "action required" in sl or "link to order" in sl:
            # A delay notice or a sign-in link changes nothing the ledger records.
            return rec
        else:
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text) \
            or re.search(r"order\s+(CHP\d{6,})", subject, re.I)
        if m:
            rec.order_number = m.group(1)

        m = self._DATE_RE.search(text)
        if m:
            mo = _MONTHS.get(m.group(1)[:3].lower())
            if mo:
                rec.order_date = f"{m.group(3)}-{mo:02d}-{int(m.group(2)):02d}"

        m = self._TOTAL_RE.search(text) or self._TOTAL_FALLBACK_RE.search(text)
        if m:
            rec.total = float(m.group(2).replace(",", ""))
            if m.group(1):
                rec.currency = m.group(1).upper()

        # The Red Line Club membership rides along on RLC orders; it stays a
        # line here, and ledger_rules books it as a subscription, not stock.
        rec.items, item_currency = self._extract_items(text)
        self._attach_image(rec, html)
        # The line prices are what the cost basis is built from, so their
        # currency wins over the summary's if the two ever disagree.
        if item_currency:
            rec.currency = item_currency
        if rec.status in ("refunded",):
            rec.items = []

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.items and rec.status == "confirmed":
            rec.flag("no line items found")
        return rec

    def _extract_items(self, text: str):
        """(items, currency) — the currency comes off the line prices."""
        items, currency = [], None
        for m in self._ITEM_RE.finditer(text):
            name = _clean(m.group("name"))
            if not name or name.lower().startswith(("your order", "order #", "item")):
                continue
            if m.group("cur"):
                currency = m.group("cur").upper()
            items.append(OrderItem(
                name=name,
                sku=m.group("sku"),
                quantity=int(m.group("qty")),
                unit_price=float(m.group("price").replace(",", "")),
            ))
        return items, currency


# ── Couriers: Australia Post, StarTrack, Shippit, Starshipit ─────────────────

@register
class CarrierNoticeParser(BaseRetailerParser):
    """A courier's own notice about a parcel: on its way, waiting at a locker,
    delivered.

    These name the parcel, never the order -- so the record carries only a
    tracking number and a status, and the importer finds the order that
    parcel belongs to. They are the most reliable delivery signal there is:
    Australia Post's website turns away automated lookups, but it emails
    every parcel's progress, and so do Shippit (Kmart) and Starshipit.

    A retailer's own Shippit-branded mail (BIG W) is claimed earlier by that
    retailer's parser; only mail from the couriers' domains reaches this one.
    """
    merchant = "Courier"
    sender_domains = ("notifications.auspost.com.au", "auspost.com.au", "shippit.com",
                      "starshipit.com")

    _NUMBER_RE = re.compile(
        r"(?:Tracking number|Carrier'?s Reference|Consignment number)\s*:?\s*\n?\s*([A-Za-z0-9]{8,30})", re.I)
    _DELIVERED = ("has been delivered", "been collected", "how was your recent delivery",
                  "delivery completed", "delivered to your letterbox")
    _MOVING = ("on its way", "out for delivery", "coming today", "with driver", "ready for collection",
               "ready to collect", "awaiting collection", "tried to deliver", "we've got your parcel",
               "being prepared", "in-transit", "in transit", "has been booked")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = _clean(_html_to_text(html)) if html else _clean(plain)
        sl = subject.lower()
        if any(k in sl for k in self._DELIVERED):
            rec.status = "delivered"
        elif any(k in sl for k in self._MOVING):
            rec.status = "shipped"
        else:
            return rec          # tariffs, safe-drop settings, marketing
        if "letter" in sl:
            return rec          # a letter is not an order's parcel
        m = self._NUMBER_RE.search(text)
        if not m:
            return rec
        rec.tracking_number = m.group(1)
        fm = re.search(r"\bfrom\s+(?:\(\d+\)\s*)?(.+?)\s+(?:is|has|will)\b", subject, re.I)
        if fm:
            rec.courier_from = fm.group(1).strip()
        frm = (msg.get("From") or "").lower()
        if "startrack" in subject.lower() or "startrack" in frm:
            rec.carrier = "StarTrack"
        elif "starshipit" in frm or "shippit" in frm:
            cm = re.search(r"(?:Carrier|\n)\s*:?\s*\n?\s*(Australia Post|CouriersPlease|Couriers Please|GoPeople[^\n]*|"
                           r"Aramex|StarTrack|DHL[^\n]*|Toll[^\n]*)", text, re.I)
            rec.carrier = (cm.group(1).strip() if cm else None) or _carrier_for(rec.tracking_number)[0]
        else:
            rec.carrier = "Australia Post"
        return rec


# ── Secret Lair (Wizards of the Coast) ───────────────────────────────────────

@register
class SecretLairParser(BaseRetailerParser):
    """Secret Lair drops, sold through ESW (Scalefast) and shipped by FedEx.

    Both the confirmation and the dispatch carry the same block:

        Product name / Delivery / Quantity
        Secret Lair Commander Deck: Hatsune Miku
        Shipping
        1

    and the total is the whole order including delivery, in AUD.
    """
    merchant = "Secret Lair"
    sender_domains = ("secretlair.wizards.com", "wizards.com")

    _ORDER_RE = re.compile(r"Order number:?\s*#?\s*(\d{6,})", re.I)
    _TOTAL_RE = re.compile(r"Total:\s*\n?\s*\$\s*([\d,]+\.\d{2})", re.I)
    _DATE_RE = re.compile(r"Order date:\s*(\d{4}-\d{2}-\d{2})", re.I)
    _TRACK_RE = re.compile(r"https://tracking\.eshopworld\.com/\S+")

    def parse(self, msg) -> OrderRecord:
        rec = OrderRecord(merchant=self.merchant)
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = _clean(_html_to_text(html)) if html else _clean(plain)
        sl = subject.lower()
        if "cancel" in sl:
            rec.status = "cancelled"
        elif "refund" in sl:
            rec.status = "refunded"
        elif "on its way" in sl or "shipped" in sl:
            rec.status = "shipped"
            m = self._TRACK_RE.search(text) or self._TRACK_RE.search(html or "")
            if m:
                rec.tracking_url = m.group(0)
                rec.carrier = "ESW"
                # ESW tracks by the reference AND the order's id, together.
                pair = re.search(r"/tracking/(\d{8,}_[0-9a-f-]{36})", m.group(0))
                if pair:
                    rec.tracking_number = pair.group(1)
        elif "confirmation" in sl or "thanks for your order" in text.lower():
            rec.status = "confirmed"
        else:
            return rec
        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)
        m = self._DATE_RE.search(text)
        if m:
            rec.order_date = m.group(1)
        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))
        block = re.search(r"Product name\s*\n\s*Delivery\s*\n\s*Quantity\s*\n(.*?)(?:SHIPPING INFORMATION|Click here|SUPPORT)",
                          text, re.S | re.I)
        if block:
            lines = [l.strip() for l in block.group(1).splitlines() if l.strip()]
            for i, line in enumerate(lines):
                if line.lower() in ("shipping", "digital") or line.isdigit():
                    continue
                qty = next((int(x) for x in lines[i + 1:i + 3] if x.isdigit()), 1)
                rec.items.append(OrderItem(name=line, quantity=qty))
        if len(rec.items) == 1 and rec.total and rec.status == "confirmed":
            # One product: the total is what it cost, delivery included.
            rec.items[0].unit_price = round(rec.total / rec.items[0].quantity, 2)
        if not rec.order_number:
            rec.flag("no order number found")
        return rec


# ── Generic Shopify ───────────────────────────────────────────────────────────

@register
class ShopifyParser(BaseRetailerParser):
    """Any store on Shopify's own mail service.

    Registered LAST so a store with its own parser always wins: Mattel
    Creations is Shopify-backed too, but it sends from mattel.com and has a
    layout of its own.

    The merchant is taken from the sender's display name — "Luna Cards", not
    "Shopify". Every Shopify store would otherwise collapse into one merchant
    and their orders, stock and analytics would be indistinguishable.

    Reads the plain-text part, which is Shopify's standard template:

        Order summary
        -------------

        30th Celebration Elite Trainer Box - New × 1

        $149.00

        Subtotal ... Shipping ... Taxes ... Total

        $164.00 AUD
    """
    merchant = "Shopify"
    # t.shopifyemail.com is Shopify Email's sending domain; myshopify.com
    # covers stores that never set up a custom sender.
    #
    # A store that sends from its OWN domain still uses this template, but
    # nothing in the address says "Shopify", so each one has to be named here
    # (and in config.json's Shopify sender_patterns, which is what the IMAP
    # search actually looks for). Add the domain, not a new parser — the
    # merchant still comes from the sender's display name.
    sender_domains = ("shopifyemail.com", "myshopify.com", "shopify.com",
                      "selectcards.com.au")

    # The "#" is optional: Topps UK writes "Order UK-1264282-S". Without a hash
    # to anchor on, "Order summary" — a heading in every one of these emails —
    # would match, so the token must contain a digit.
    _ORDER_RE = re.compile(
        r"Order\s*#?\s*(?=[A-Za-z0-9-]*\d)([A-Za-z0-9][A-Za-z0-9-]{2,})",
        re.IGNORECASE)
    # Shopify is not an Australian shop front: a UK store bills in "£400.00",
    # a European one in "€". Matching only "$" silently lost every amount and
    # dropped the order into the review queue with no total and no items.
    _SYM = r"[$£€¥]?\s*"
    # "Total" then the amount on its own line; the currency code follows it.
    _TOTAL_RE = re.compile(
        r"^Total\s*$\s*\n+\s*" + _SYM + r"(?P<amount>[\d,]+\.\d{2})\s*(?P<cur>[A-Z]{3})?\s*$",
        re.IGNORECASE | re.MULTILINE)
    _SUBTOTAL_RE = re.compile(
        r"^Subtotal\s*$\s*\n+\s*" + _SYM + r"([\d,]+\.\d{2})", re.IGNORECASE | re.MULTILINE)
    # "<name> × <qty>" then its price. The price is the LINE total in Shopify's
    # template, not the unit price — dividing is what keeps a 2-unit line from
    # recording twice its real cost.
    _ITEM_RE = re.compile(
        r"^(?P<name>.+?)\s*[×x]\s*(?P<qty>\d+)\s*$\s*\n+\s*"
        + _SYM + r"(?P<line_total>[\d,]+\.\d{2})",
        re.MULTILINE)

    # Shopify's own notification subjects. A store sending from its own domain
    # (Downies, Mastercoins, Mattel Creations Australia via retailors.com) is
    # still recognisable by these, so the sender list stops being the only way
    # in. Registered last, so any store with a parser of its own still wins.
    _TEMPLATE_SUBJECT_RE = re.compile(
        r"^(?:re:\s*)?(?:"
        r"order\s+#?\s*[A-Za-z0-9-]*\d[A-Za-z0-9-]*\s+(?:confirmed|received|has been cancell?ed|is confirmed)"
        r"|a shipment from order\s+#?\s*[A-Za-z0-9-]*\d[A-Za-z0-9-]*\s+(?:is|has)\b"
        r"|your .{0,60}\border\b.{0,30}\b(?:has been received|is confirmed|has been refunded|is being refunded)"
        r"|refund notification"
        r")", re.IGNORECASE)

    # A person's mailbox is never a store, whatever the subject says.
    _PERSONAL_RE = re.compile(r"@(?:gmail|googlemail|outlook|hotmail|live|yahoo|bigpond)\.", re.I)

    def matches(self, from_addr: str, subject: str) -> bool:
        fa = (from_addr or "").lower()
        if any(d in fa for d in self.sender_domains):
            return True
        if self._PERSONAL_RE.search(fa):
            return False
        return bool(self._TEMPLATE_SUBJECT_RE.search(_clean(subject or "")))

    # "Australia Post tracking number: 34NTQ0000001",
    # "Global-e tracking number: EPG000000000000001", "Tracking number: ..."
    _TRACKING_RE = re.compile(
        r"(?:(?P<carrier>[A-Z][A-Za-z.&\- ]{1,30}?)\s+)?tracking\s+(?:number|#)\s*:?\s*\n?\s*"
        r"(?P<num>[A-Z0-9]{8,30})\b", re.IGNORECASE)
    _SHIPMENT_ITEM_RE = re.compile(r"^(?P<name>[^\n$£€]{3,}?)\s*[×x]\s*(?P<qty>\d+)\s*$", re.MULTILINE)
    _REFUND_RE = re.compile(
        r"(?:refund(?:ed)?\s*(?:total|amount)?|total\s+(?:amount\s+)?refunded|amount\s+refunded)"
        r"\s*:?\s*\n?\s*(?:[A-Z]{3}\s*)?" + r"[$£€¥]?\s*" + r"([\d,]+\.\d{2})", re.IGNORECASE)

    def _store_name(self, from_addr: str) -> str:
        """The display name in "Luna Cards <store+123@t.shopifyemail.com>"."""
        name = _clean(_decode_header(from_addr or "")).strip()
        m = re.match(r'^\s*"?([^"<]+?)"?\s*<', name)
        if m and m.group(1).strip():
            return m.group(1).strip()
        return self.merchant

    # Not orders, whatever the subject: a raffle entry ("you won't be charged
    # unless your entry is successful"), Shopify billing the store owner, the
    # "link to your order" sign-in email.
    _NOT_ORDER_RE = re.compile(
        r"thanks for entering|entry confirmation|your entry is confirmed|bill for\b|link to order",
        re.IGNORECASE)

    def parse(self, msg) -> OrderRecord:
        from_addr = msg.get("From", "")
        rec = OrderRecord(merchant=self._store_name(from_addr))
        subject = _clean(_decode_header(msg.get("Subject", "")))
        plain, html = _get_bodies(msg)
        text = (plain or "") or (_html_to_text(html) if html else "")
        text = text.replace("\u200c", "").replace("\u00a0", " ")
        head = subject + "\n" + text[:1500] + "\n" + (_html_to_text(html)[:1500] if html else "")
        if self._NOT_ORDER_RE.search(head) or "billing@shopify.com" in (from_addr or "").lower():
            return rec          # no number, no items: not an order

        flat = text + "\n" + (_html_to_text(html) if html and plain else "")
        flat = flat.replace("\u200c", "").replace("\u00a0", " ")

        sl = subject.lower()
        if "refund" in sl:
            rec.status = "refunded"
            m = self._REFUND_RE.search(flat)
            if m:
                rec.refund_amount = float(m.group(1).replace(",", ""))
        elif "cancel" in sl:
            rec.status = "cancelled"
        elif "has been delivered" in sl or "was delivered" in sl:
            rec.status = "delivered"
        elif ("shipped" in sl or "on its way" in sl or "on the way" in sl
              or "out for delivery" in sl):
            rec.status = "shipped"
        else:
            # confirmed / received / "is being processed" / "is under processing"
            rec.status = "confirmed"

        m = self._ORDER_RE.search(subject) or self._ORDER_RE.search(text)
        if m:
            rec.order_number = m.group(1)

        m = self._TRACKING_RE.search(flat)
        if m and rec.status in ("shipped", "delivered"):
            rec.tracking_number = m.group("num")
            guessed, rec.tracking_url = _carrier_for(rec.tracking_number)
            named = _clean(m.group("carrier") or "").strip()
            rec.carrier = guessed or (named if named and named.lower() not in ("your", "the") else None)

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group("amount").replace(",", ""))
            if m.group("cur"):
                rec.currency = m.group("cur").upper()
        else:
            m = self._SUBTOTAL_RE.search(text)
            if m:
                rec.total = float(m.group(1).replace(",", ""))

        htext = _html_to_text(html).replace("\u200c", "").replace("\u00a0", " ") if html else ""
        rec.items = next((found for found in (
            self._tidy(src()) for src in (lambda: self._html_items(html), lambda: self._extract_items(text),
                                          lambda: self._listed_items(htext), lambda: self._listed_items(text)))
            if found), [])
        if rec.total is None:
            # WooCommerce prints "Total:" then "$" then the figure, a line each.
            m = re.search(r"(?m)^\s*Total:?\s*\n?\s*[$£€]?\s*\n?\s*([\d,]+\.\d{2})", htext or text)
            if m:
                rec.total = float(m.group(1).replace(",", ""))
        if rec.status in ("shipped", "delivered"):
            rec.items = (self._tidy(self._html_items(html)) or self._tidy(self._shipment_items(flat))
                         or rec.items)
        if rec.status in ("refunded",):
            rec.items = []
        self._attach_image(rec, html)

        if not rec.order_number:
            rec.flag("no order number found")
        if not rec.items and rec.status == "confirmed":
            rec.flag("no line items found")
        return rec

    @staticmethod
    def _tidy(items):
        """Plain-text parts carry the product's link and the layout's tabs
        inside the name; neither is part of it."""
        for it in items:
            it.name = re.sub(r"\s+", " ", re.sub(r"\(?\s*https?://\S+\s*\)?", " ", it.name)).strip(" -–—")
        return [it for it in items if it.name]

    def _html_items(self, html) -> list:
        """Shopify's notification markup: one .order-list__item per line, the
        title "Name × 2" (a long name wraps in plain text, which is how the
        Skyline came out as "(BNR32)"), and the LINE price."""
        if not html or "order-list__item" not in html:
            return []
        from bs4 import BeautifulSoup
        items = []
        for tr in BeautifulSoup(html, "lxml").select("tr.order-list__item"):
            t = tr.select_one(".order-list__item-title")
            if not t:
                continue
            title = re.sub(r"\s+", " ", t.get_text(" ", strip=True).replace("\xa0", " "))
            m = re.match(r"^(.*?)\s*[×x]\s*(\d+)$", title)
            name, qty = (m.group(1), int(m.group(2))) if m else (title, 1)
            pr = tr.select_one(".order-list__item-price")
            pm = re.search(r"([\d,]+\.\d{2})", pr.get_text(" ", strip=True)) if pr else None
            line = float(pm.group(1).replace(",", "")) if pm else None
            if name.strip():
                items.append(OrderItem(name=_clean(name).strip(" -–—"), quantity=qty or 1,
                                       unit_price=round(line / qty, 2) if line is not None and qty else None))
        return items

    _QTY_LINE_RE = re.compile(r"^(?:(?P<name>.*\S)\s+)?[×x]\s*(?P<qty>\d{1,4})$")
    _ITEMS_START_RE = re.compile(r"^(?:order summary|items ordered|product)\s*$", re.I | re.M)
    _ITEMS_STOP_RE = re.compile(r"^\s*(?:subtotal|sub total)\b", re.I | re.M)
    _NOT_ITEM_RE = re.compile(r"^(?:subtotal|total|shipping|quantity|price|product|qty)\b", re.I)

    def _listed_items(self, text: str) -> list:
        """Any other store's list: a name, "x 1" / "×1", then a price -- the
        layout Downies' own template and WooCommerce shops both use."""
        start = self._ITEMS_START_RE.search(text)
        if not start:
            return []
        block = text[start.end():]
        stop = self._ITEMS_STOP_RE.search(block)
        block = block[:stop.start()] if stop else block
        lines = [l.strip() for l in block.splitlines()]
        items = []
        for i, l in enumerate(lines):
            m = self._QTY_LINE_RE.match(l)
            if not m:
                continue
            name = m.group("name")
            if not name:
                j = i - 1
                while j >= 0 and not lines[j]:
                    j -= 1
                name = lines[j] if j >= 0 else None
            if not name or self._NOT_ITEM_RE.match(name) or name.startswith("$"):
                continue
            after = " ".join([x for x in lines[i + 1:i + 12] if x][:3])
            pm = re.search(r"[$£€]\s*([\d,]+\.\d{2})", after)
            qty = int(m.group("qty")) or 1
            line = float(pm.group(1).replace(",", "")) if pm else None
            name = re.sub(r"\(?\s*https?://\S+\s*\)?", "", name)
            name = re.sub(r"\s+", " ", _clean(name)).strip(" -–—")
            if not name:
                continue
            items.append(OrderItem(name=name, quantity=qty,
                                   unit_price=round(line / qty, 2) if line is not None else None))
        return items

    def _shipment_items(self, text: str) -> list:
        """"Items in this shipment": names and quantities, no prices."""
        start = re.search(r"^Items in this shipment\s*$", text, re.IGNORECASE | re.MULTILINE)
        if not start:
            return []
        block = text[start.end():start.end() + 2000]
        stop = re.search(r"^(?:If you have any questions|Customer information|Shipping address)",
                         block, re.IGNORECASE | re.MULTILINE)
        block = block[:stop.start()] if stop else block
        return [OrderItem(name=_clean(m.group("name")).strip(" -–—"), quantity=int(m.group("qty")))
                for m in self._SHIPMENT_ITEM_RE.finditer(block) if _clean(m.group("name")).strip()]

    def _extract_items(self, text: str) -> list:
        """Only what's inside the Order summary block.

        Shopify puts the store's own blurb above it, and the customer's address
        below — both full of lines that a looser pattern would read as products.
        """
        start = re.search(r"^Order summary\s*$", text, re.IGNORECASE | re.MULTILINE)
        block = text[start.end():] if start else text
        stop = re.search(r"^(?:Subtotal|Customer information)\s*$",
                         block, re.IGNORECASE | re.MULTILINE)
        if stop:
            block = block[:stop.start()]

        items = []
        for m in self._ITEM_RE.finditer(block):
            name = _clean(m.group("name")).strip(" -–—")
            qty = int(m.group("qty")) or 1
            line_total = float(m.group("line_total").replace(",", ""))
            if not name:
                continue
            items.append(OrderItem(
                name=name,
                sku=None,
                quantity=qty,
                unit_price=round(line_total / qty, 2) if qty else line_total,
            ))
        return items
