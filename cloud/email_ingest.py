"""Server-side email ingestion — the local EmailChecker running against the cloud DB.

The parsers and IMAP logic are reused verbatim from email_parser.py; only the
persistence layer differs. _CloudDB implements the seven database.* functions the
checker touches, mirroring the local semantics (dedupe by email_uid, status-rank
upgrade, backfill-never-blank), so both surfaces ingest identically.

Credentials come from the environment (never code, never the repo):
    IMAP_HOST / IMAP_PORT / IMAP_USERNAME / IMAP_PASSWORD    single account
    IMAP_ACCOUNTS='[{"host":...,"username":...,"password":...}, ...]'  several
    IMAP_SCAN_DAYS  how far back to search (default 30)
"""
import datetime
import json
import os

from sqlalchemy import select

from .models import Order, OrderItem, ParseFailure, ProductCache
from .stock import merge_stock_in

_STATUS_RANK = {"confirmed": 1, "shipped": 2, "delivered": 3, "cancelled": 4, "refunded": 4}

# Same sender patterns the app ships with — domains, not secrets.
DEFAULT_MERCHANTS = {
    "Amazon": {"enabled": True, "sender_patterns": ["amazon.com", "amazon.com.au"]},
    "Target": {"enabled": True, "sender_patterns": [
        "target.com.au", "targetnewsletter.com.au", "e.target.com.au",
        "em.target.com.au", "email.target.com.au"]},
    "Kmart": {"enabled": True, "sender_patterns": ["kmart.com.au"]},
    "Shopify": {"enabled": True, "sender_patterns": ["myshopify.com", "shopify.com"]},
    "BigW": {"enabled": True, "sender_patterns": ["bigw.com.au"]},
    "JBHiFi": {"enabled": True, "sender_patterns": ["order.jbhifi.com.au", "jbhifi.com.au"]},
}

_ORDER_COLS = (
    "merchant", "order_number", "status", "item_description", "amount", "currency",
    "order_date", "shipped_date", "tracking_number", "tracking_url", "carrier",
    "email_subject", "email_from", "email_received_date", "email_uid", "notes", "quantity",
    "delivery_method", "estimated_delivery", "pickup_location",
)


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class _CloudDB:
    """database.py's ingestion surface, backed by a SQLAlchemy session.
    Every row it creates is stamped with `uid` so ingested orders land in the
    right user's account."""

    def __init__(self, session, uid=None):
        self.s = session
        self.uid = uid

    # ── order persistence ────────────────────────────────────────────────

    def _auto_add_inventory(self, row: Order):
        """Delivered order → stock on hand (weighted-avg cost + FIFO batch),
        mirroring database._auto_add_inventory."""
        name = (row.item_description or (row.items[0].name if row.items else "") or "").strip()
        if not name or (row.status or "") != "delivered":
            return
        qty = int(row.quantity or 1)
        amount = float(row.amount or 0)
        merge_stock_in(self.s, name, qty, round(amount / qty, 2) if qty > 0 else 0,
                       retailer=row.merchant, order_number=row.order_number, uid=self.uid)

    def _by_uid(self, email_uid):
        if not email_uid:
            return None
        return self.s.execute(select(Order).where(Order.email_uid == email_uid)).scalars().first()

    def _by_number(self, merchant, order_number):
        if not (merchant and order_number):
            return None
        return (self.s.execute(select(Order)
                               .where(Order.merchant == merchant, Order.order_number == order_number)
                               .order_by(Order.created_at.desc()))
                .scalars().first())

    def save_order_record(self, order: dict, items: list):
        """Dedupe by email_uid; merge into (merchant, order_number) with status-rank
        upgrade + backfill; else insert. Items replace only when the email has them."""
        if self._by_uid(order.get("email_uid")):
            return None

        existing = self._by_number(order.get("merchant"), order.get("order_number"))
        if existing:
            row = existing
            row.email_uid = order.get("email_uid")
            new_status = order.get("status") or ""
            if _STATUS_RANK.get(new_status, 0) > _STATUS_RANK.get(row.status or "", 0):
                row.status = new_status
                if new_status == "shipped":
                    row.shipped_date = order.get("shipped_date") or _now().isoformat()
            for f in ("item_description", "amount", "order_date", "delivery_method",
                      "estimated_delivery", "pickup_location", "quantity"):
                if order.get(f) is not None and getattr(row, f) in (None, ""):
                    setattr(row, f, order[f])
            if order.get("tracking_number"):
                row.tracking_number = order["tracking_number"]
                row.tracking_url = order.get("tracking_url")
                row.carrier = order.get("carrier")
            if order.get("estimated_delivery"):
                row.estimated_delivery = order["estimated_delivery"]
        else:
            row = Order(user_id=self.uid, **{k: order.get(k) for k in _ORDER_COLS})
            self.s.add(row)
        self.s.flush()

        if items:
            row.items.clear()
            for it in items:
                row.items.append(OrderItem(name=it.get("name"), sku=it.get("sku"),
                                           quantity=it.get("quantity", 1),
                                           unit_price=it.get("unit_price")))
        if (order.get("status") or row.status) == "delivered":
            self._auto_add_inventory(row)
        self.s.commit()
        return row.id

    def upsert_order_by_uid(self, data: dict):
        """Legacy-parser path: insert, or upgrade status on the same order number."""
        if self._by_uid(data.get("email_uid")):
            return False
        existing = self._by_number(data.get("merchant"), data.get("order_number"))
        new_status = data.get("status", "confirmed")
        if existing:
            if _STATUS_RANK.get(new_status, 0) > _STATUS_RANK.get(existing.status or "", 0):
                existing.status = new_status
                existing.email_uid = data.get("email_uid")
                if new_status == "shipped":
                    existing.shipped_date = data.get("shipped_date") or _now().isoformat()
                    existing.tracking_number = data.get("tracking_number")
                    existing.tracking_url = data.get("tracking_url")
                    existing.carrier = data.get("carrier")
                self.s.commit()
                return True
            return False
        row = Order(user_id=self.uid, **{k: data.get(k) for k in _ORDER_COLS})
        self.s.add(row)
        self.s.flush()
        if row.status == "delivered":
            self._auto_add_inventory(row)
        self.s.commit()
        return True

    # ── backfills ────────────────────────────────────────────────────────

    def fill_missing_items(self, email_uid, item_description=None, order_date=None):
        row = self._by_uid(email_uid)
        if not row:
            return False
        changed = False
        if item_description and not row.item_description:
            row.item_description = item_description
            changed = True
        if order_date and not row.order_date:
            row.order_date = order_date
            changed = True
        if changed:
            self.s.commit()
        return changed

    def fill_missing_tracking(self, email_uid, tracking_number, carrier, tracking_url):
        if not tracking_number:
            return False
        row = self._by_uid(email_uid)
        if not row:
            return False
        row.tracking_number = tracking_number
        row.carrier = carrier or row.carrier
        row.tracking_url = tracking_url or row.tracking_url
        self.s.commit()
        return True

    # ── review queue ─────────────────────────────────────────────────────

    def record_parse_failure(self, email_uid, merchant_guess, subject, from_hdr,
                             received_date, reasons):
        if self.s.execute(select(ParseFailure)
                          .where(ParseFailure.email_uid == email_uid)).scalars().first():
            return
        self.s.add(ParseFailure(user_id=self.uid, email_uid=email_uid,
                                merchant_guess=merchant_guess,
                                email_subject=subject, email_from=from_hdr,
                                email_received_date=received_date,
                                reasons="; ".join(reasons or [])))
        self.s.commit()

    # ── product-name cache (Kmart enrichment) ────────────────────────────

    def get_cached_product(self, retailer, sku):
        pc = self.s.get(ProductCache, {"retailer": retailer, "sku": str(sku)})
        return pc.product_name if pc else None

    def cache_product(self, retailer, sku, product_name):
        pc = self.s.get(ProductCache, {"retailer": retailer, "sku": str(sku)})
        if pc:
            pc.product_name = product_name
        else:
            self.s.add(ProductCache(retailer=retailer, sku=str(sku), product_name=product_name))
        self.s.commit()


def _config_from_env():
    accounts = []
    raw = os.environ.get("IMAP_ACCOUNTS")
    if raw:
        accounts = json.loads(raw)
    elif os.environ.get("IMAP_USERNAME"):
        accounts = [{
            "host": os.environ.get("IMAP_HOST", "imap.gmail.com"),
            "port": int(os.environ.get("IMAP_PORT", "993")),
            "username": os.environ["IMAP_USERNAME"],
            "password": os.environ.get("IMAP_PASSWORD", ""),
        }]
    if not accounts:
        return None
    return {
        "imap": {
            "accounts": accounts,
            "scan_days_back": int(os.environ.get("IMAP_SCAN_DAYS", "30")),
        },
        "merchants": DEFAULT_MERCHANTS,
    }


def _config_for_user(session, uid):
    """The user's own inbox from the encrypted settings store (`imap:<uid>`), or
    None if they haven't connected one. Never falls back to anyone else's inbox."""
    if uid is None:
        return None
    from .secrets import _fernet, get_secret
    if _fernet() is None:
        return None
    try:
        imap = get_secret(session, f"imap:{uid}")
    except Exception:
        imap = None
    if not imap or not imap.get("username"):
        return None
    return {
        "imap": {
            "accounts": [{
                "host": imap.get("host", "imap.gmail.com"),
                "port": int(imap.get("port", 993)),
                "username": imap["username"],
                "password": imap.get("password", ""),
            }],
            "scan_days_back": int(imap.get("scan_days_back", 30)),
        },
        "merchants": DEFAULT_MERCHANTS,
    }


def run_email_check(session, days=None, uid=None, allow_env_fallback=False):
    """Poll `uid`'s connected inbox and ingest orders into the cloud DB.
    Returns {"processed": n}. Raises ValueError when no inbox is connected.

    The server's IMAP_* env inbox is only used when `allow_env_fallback` is set
    (owner/admin) — a customer without their own connection is told to add one,
    and never has someone else's mailbox polled into their account."""
    import email_parser  # local module; reused like tracking_providers/kmart_catalog

    config = _config_for_user(session, uid)
    if config is None and allow_env_fallback:
        config = _config_from_env()
    if config is None or not config["imap"]["accounts"]:
        raise ValueError("No inbox connected — add your email in Settings → Email.")

    adapter = _CloudDB(session, uid=uid)
    original = email_parser.database
    email_parser.database = adapter          # swap the persistence layer
    try:
        checker = email_parser.EmailChecker(config, days_override=days)
        processed = checker.check_and_process()
    finally:
        email_parser.database = original
    return {"processed": processed}
