"""ORM models for the cloud backend — the single source of truth.

Mirrors the local Flask/SQLite schema so data migrates cleanly. Every user-owned
table carries a nullable `user_id` now so multi-tenant + row-level security can be
layered on later without a rewrite (single-user v1 leaves it null / a default user).
"""
import datetime

from sqlalchemy import Column, Float, ForeignKey, Integer, JSON, String, Text, DateTime
from sqlalchemy.orm import relationship

from .db import Base


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String)
    api_key = Column(String, unique=True, index=True)
    whop_user_id = Column(String, unique=True, index=True)
    whop_username = Column(String)
    membership_status = Column(String)      # active | trialing | expired | canceled | none
    plan_id = Column(String)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)  # e.g. "local:<sqlite id>" for import idempotency
    merchant = Column(String, index=True)
    order_number = Column(String, index=True)
    status = Column(String, index=True)
    item_description = Column(Text)
    amount = Column(Float)
    currency = Column(String, default="AUD")
    order_date = Column(String)
    shipped_date = Column(String)
    tracking_number = Column(String)
    tracking_url = Column(String)
    carrier = Column(String)
    delivery_method = Column(String)
    estimated_delivery = Column(String)
    pickup_location = Column(String)
    quantity = Column(Integer)
    email_uid = Column(String, index=True)      # "<Merchant>:<imap uid>" — ingestion dedupe key
    email_subject = Column(Text)
    email_from = Column(String)
    email_received_date = Column(String)
    notes = Column(Text)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")
    tracking = relationship("TrackingSnapshot", back_populates="order",
                            uselist=False, cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), index=True)
    name = Column(Text)
    sku = Column(String)
    quantity = Column(Integer)
    unit_price = Column(Float)

    order = relationship("Order", back_populates="items")


class TrackingSnapshot(Base):
    __tablename__ = "tracking_snapshots"
    order_id = Column(Integer, ForeignKey("orders.id"), primary_key=True)
    tracking_number = Column(String)
    carrier = Column(String)
    status = Column(String)
    last_location = Column(String)
    estimated_delivery = Column(String)
    events = Column(JSON)
    checked_at = Column(DateTime, default=_now, onupdate=_now)

    order = relationship("Order", back_populates="tracking")


class ProductCache(Base):
    __tablename__ = "product_cache"
    retailer = Column(String, primary_key=True)
    sku = Column(String, primary_key=True)
    product_name = Column(Text)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class InventoryItem(Base):
    __tablename__ = "inventory"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)  # e.g. "local:<sqlite id>" for import idempotency
    product_name = Column(Text)
    sku = Column(String, index=True)
    category = Column(String)
    retailer = Column(String)
    order_number = Column(String)
    quantity = Column(Integer, default=0)
    cost_price = Column(Float, default=0.0)
    sale_price = Column(Float)
    notes = Column(Text)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    sales = relationship("Sale", back_populates="item")
    batches = relationship("InventoryBatch", back_populates="item",
                           cascade="all, delete-orphan")


class InventoryBatch(Base):
    """A cost lot: units received together at one price. FIFO consumption uses
    these so profit reflects what each unit actually cost, not a blended average."""
    __tablename__ = "inventory_batches"
    id = Column(Integer, primary_key=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)
    inventory_id = Column(Integer, ForeignKey("inventory.id"), index=True)
    quantity_remaining = Column(Integer, default=0)
    cost_per_unit = Column(Float, default=0.0)
    received_at = Column(DateTime, default=_now)

    item = relationship("InventoryItem", back_populates="batches")


class Sale(Base):
    __tablename__ = "sales"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)  # e.g. "local:<sqlite id>" for import idempotency
    inventory_id = Column(Integer, ForeignKey("inventory.id"), index=True, nullable=True)
    preorder_id = Column(Integer, ForeignKey("preorders.id"), index=True, nullable=True)
    product_name = Column(Text)
    quantity_sold = Column(Integer, default=1)
    sale_price = Column(Float, default=0.0)   # per-unit (matches the app's semantics)
    cost_price = Column(Float, default=0.0)   # per-unit
    shipping_cost = Column(Float, default=0.0)
    sale_date = Column(String, index=True)
    order_ref = Column(String)
    platform = Column(String)
    status = Column(String, default="completed", index=True)
    notes = Column(Text)
    created_at = Column(DateTime, default=_now)

    item = relationship("InventoryItem", back_populates="sales")


class Preorder(Base):
    __tablename__ = "preorders"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)  # e.g. "local:<sqlite id>" for import idempotency
    product_name = Column(Text)
    supplier = Column(String)
    order_number = Column(String)
    quantity = Column(Integer, default=1)
    unit_cost = Column(Float, default=0.0)
    amount_paid = Column(Float, default=0.0)
    expected_date = Column(String)
    status = Column(String, default="pending", index=True)   # pending | arrived | cancelled
    notes = Column(Text)
    arrived_at = Column(DateTime)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Expense(Base):
    __tablename__ = "expenses"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    source_ref = Column(String, unique=True, index=True, nullable=True)  # e.g. "local:<sqlite id>" for import idempotency
    description = Column(Text)
    amount = Column(Float, default=0.0)
    category = Column(String, default="Other")
    expense_date = Column(String, index=True)
    notes = Column(Text)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class Setting(Base):
    """Encrypted key→value store for server-side secrets (eBay OAuth bundle etc.).
    Values are Fernet ciphertext — a DB dump alone reveals nothing without the
    MM_SECRET_KEY held only in the host's environment."""
    __tablename__ = "settings"
    key = Column(String, primary_key=True)
    value = Column(Text)                      # Fernet token, never plaintext
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class ParseFailure(Base):
    __tablename__ = "parse_failures"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    email_uid = Column(String, unique=True, index=True)
    merchant_guess = Column(String)
    email_subject = Column(Text)
    email_from = Column(String)
    email_received_date = Column(String)
    reasons = Column(Text)
    status = Column(String, default="open", index=True)   # open | resolved
    created_at = Column(DateTime, default=_now)


class EbayListing(Base):
    __tablename__ = "ebay_listings"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=True)
    sku = Column(String, index=True)
    inventory_id = Column(Integer)
    title = Column(Text)
    description = Column(Text)
    condition = Column(String)
    category_id = Column(String)
    price = Column(Float)
    quantity = Column(Integer)
    currency = Column(String, default="AUD")
    marketplace = Column(String, default="EBAY_AU")
    image_urls = Column(JSON)
    aspects = Column(JSON)
    offer_id = Column(String)
    ebay_listing_id = Column(String)
    status = Column(String, index=True)          # draft | published | ended | error
    error = Column(Text)
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)
