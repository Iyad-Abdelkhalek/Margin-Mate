"""Retailer email parsers (Phase 1).

Each retailer parser is a class implementing BaseRetailerParser, registered in
PARSER_REGISTRY via the @register decorator and selected by sender domain /
subject pattern. `parse_order_email(msg)` returns an OrderRecord, or None when
no registered parser recognises the sender.
"""
import re
from dataclasses import dataclass, field
from datetime import timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime

# Invisible BiDi/format characters (e.g. U+2066 FSI, U+202B RLE) that retailers
# embed around numbers — they silently break \b anchors and literal matching.
_FORMAT_CHARS = re.compile(r"[​‎‏‪-‮⁦-⁩﻿]")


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


_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
             "friday": 4, "saturday": 5, "sunday": 6}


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


@dataclass
class OrderRecord:
    merchant: str
    status: str | None = None            # confirmed | shipped | delivered | cancelled
    order_number: str | None = None
    order_date: str | None = None        # YYYY-MM-DD
    items: list = field(default_factory=list)
    total: float | None = None
    currency: str = "AUD"
    delivery_method: str | None = None   # delivery | pickup
    estimated_delivery: str | None = None
    pickup_location: str | None = None
    tracking_number: str | None = None
    carrier: str | None = None
    tracking_url: str | None = None
    needs_review: bool = False
    review_reasons: list = field(default_factory=list)

    def flag(self, reason: str):
        self.needs_review = True
        self.review_reasons.append(reason)


# ── Registry ──────────────────────────────────────────────────────────────────

PARSER_REGISTRY = []


def register(cls):
    PARSER_REGISTRY.append(cls())
    return cls


class BaseRetailerParser:
    merchant = "Unknown"
    sender_domains = ()      # e.g. ("amazon.com.au",)

    def matches(self, from_addr: str, subject: str) -> bool:
        fa = from_addr.lower()
        return any(d in fa for d in self.sender_domains)

    def parse(self, msg) -> OrderRecord:
        raise NotImplementedError


def find_parser(msg):
    from_addr = _decode_header(msg.get("From", ""))
    subject = _clean(_decode_header(msg.get("Subject", "")))
    for parser in PARSER_REGISTRY:
        if parser.matches(from_addr, subject):
            return parser
    return None


def parse_order_email(msg):
    """Parse an email Message into an OrderRecord, or None if no parser matches."""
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
        elif sl.startswith("shipped"):
            rec.status = "shipped"
        elif sl.startswith("delivered"):
            rec.status = "delivered"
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

        m = self._TOTAL_RE.search(text)
        if m:
            rec.total = float(m.group(1).replace(",", ""))
            rec.currency = m.group(2)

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
        if not rec.status:
            rec.flag("could not determine status")

        return rec
