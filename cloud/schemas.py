"""Pydantic request/response models for the cloud API."""
from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict


class OrderItemIn(BaseModel):
    name: str
    sku: Optional[str] = None
    quantity: Optional[int] = None
    unit_price: Optional[float] = None


class OrderItemOut(OrderItemIn):
    id: int
    model_config = ConfigDict(from_attributes=True)


class TrackingOut(BaseModel):
    tracking_number: Optional[str] = None
    carrier: Optional[str] = None
    status: Optional[str] = None
    last_location: Optional[str] = None
    estimated_delivery: Optional[str] = None
    events: Optional[Any] = None
    model_config = ConfigDict(from_attributes=True)


class TrackingIn(BaseModel):
    tracking_number: Optional[str] = None
    carrier: Optional[str] = None
    status: Optional[str] = None
    last_location: Optional[str] = None
    estimated_delivery: Optional[str] = None
    events: Optional[Any] = None


class OrderIn(BaseModel):
    merchant: str
    order_number: Optional[str] = None
    status: str = "confirmed"
    amount: Optional[float] = None
    currency: str = "AUD"
    order_date: Optional[str] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None
    carrier: Optional[str] = None
    delivery_method: Optional[str] = None
    estimated_delivery: Optional[str] = None
    pickup_location: Optional[str] = None
    quantity: Optional[int] = None
    items: List[OrderItemIn] = []


class OrderUpdate(BaseModel):
    """Partial update — only provided fields change."""
    status: Optional[str] = None
    amount: Optional[float] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None
    carrier: Optional[str] = None
    estimated_delivery: Optional[str] = None
    pickup_location: Optional[str] = None


class OrderOut(BaseModel):
    id: int
    merchant: Optional[str] = None
    order_number: Optional[str] = None
    status: Optional[str] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    order_date: Optional[str] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None
    carrier: Optional[str] = None
    estimated_delivery: Optional[str] = None
    pickup_location: Optional[str] = None
    quantity: Optional[int] = None
    items: List[OrderItemOut] = []
    tracking: Optional[TrackingOut] = None
    model_config = ConfigDict(from_attributes=True)


class ProductCacheIn(BaseModel):
    retailer: str
    sku: str
    product_name: str


class ProductCacheOut(ProductCacheIn):
    model_config = ConfigDict(from_attributes=True)


class InventoryIn(BaseModel):
    product_name: str
    sku: Optional[str] = None
    category: Optional[str] = None
    retailer: Optional[str] = None
    order_number: Optional[str] = None
    quantity: int = 0
    cost_price: float = 0.0
    sale_price: Optional[float] = None
    notes: Optional[str] = None


class InventoryUpdate(BaseModel):
    """Partial update — only provided fields change."""
    product_name: Optional[str] = None
    sku: Optional[str] = None
    category: Optional[str] = None
    retailer: Optional[str] = None
    order_number: Optional[str] = None
    quantity: Optional[int] = None
    cost_price: Optional[float] = None
    sale_price: Optional[float] = None
    notes: Optional[str] = None


class InventoryOut(InventoryIn):
    id: int
    model_config = ConfigDict(from_attributes=True)


class SellIn(BaseModel):
    """Sell from inventory. `sale_price` is the TOTAL received for the lot
    (the stored per-unit price is total / quantity, matching the app).
    `presale`: record the sale now, decrement stock later via /sales/{id}/fulfill."""
    quantity_sold: int = 1
    sale_price: float
    sale_date: Optional[str] = None
    platform: Optional[str] = None
    order_ref: Optional[str] = None
    shipping_cost: float = 0.0
    notes: Optional[str] = None
    presale: bool = False


class SaleIn(BaseModel):
    """Manual sale not linked to inventory (cost basis supplied directly).
    `sale_price` is the TOTAL for the lot, like SellIn. A presale may link a
    `preorder_id` — fulfilling it auto-arrives that preorder."""
    product_name: str
    quantity_sold: int = 1
    sale_price: float
    cost_price: float = 0.0            # per-unit
    sale_date: Optional[str] = None
    platform: Optional[str] = None
    order_ref: Optional[str] = None
    shipping_cost: float = 0.0
    notes: Optional[str] = None
    presale: bool = False
    preorder_id: Optional[int] = None


class SaleOut(BaseModel):
    id: int
    inventory_id: Optional[int] = None
    preorder_id: Optional[int] = None
    product_name: Optional[str] = None
    quantity_sold: Optional[int] = None
    sale_price: Optional[float] = None
    cost_price: Optional[float] = None
    shipping_cost: Optional[float] = None
    sale_date: Optional[str] = None
    order_ref: Optional[str] = None
    platform: Optional[str] = None
    status: Optional[str] = None
    notes: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class PreorderIn(BaseModel):
    product_name: str
    supplier: Optional[str] = None
    order_number: Optional[str] = None
    quantity: int = 1
    unit_cost: float = 0.0
    amount_paid: float = 0.0
    expected_date: Optional[str] = None
    status: str = "pending"
    notes: Optional[str] = None


class PreorderUpdate(BaseModel):
    product_name: Optional[str] = None
    supplier: Optional[str] = None
    order_number: Optional[str] = None
    quantity: Optional[int] = None
    unit_cost: Optional[float] = None
    amount_paid: Optional[float] = None
    expected_date: Optional[str] = None
    status: Optional[str] = None
    notes: Optional[str] = None


class PreorderOut(PreorderIn):
    id: int
    arrived_at: Optional[Any] = None
    model_config = ConfigDict(from_attributes=True)


class ExpenseIn(BaseModel):
    description: str
    amount: float
    category: str = "Other"
    expense_date: Optional[str] = None
    notes: Optional[str] = None


class ExpenseUpdate(BaseModel):
    description: Optional[str] = None
    amount: Optional[float] = None
    category: Optional[str] = None
    expense_date: Optional[str] = None
    notes: Optional[str] = None


class ExpenseOut(ExpenseIn):
    id: int
    model_config = ConfigDict(from_attributes=True)


class EbayListingIn(BaseModel):
    sku: Optional[str] = None
    inventory_id: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    condition: Optional[str] = None
    category_id: Optional[str] = None
    price: Optional[float] = None
    quantity: Optional[int] = None
    currency: str = "AUD"
    marketplace: str = "EBAY_AU"
    image_urls: Optional[Any] = None
    aspects: Optional[Any] = None
    offer_id: Optional[str] = None
    ebay_listing_id: Optional[str] = None
    status: str = "draft"
    error: Optional[str] = None


class EbayListingOut(EbayListingIn):
    id: int
    model_config = ConfigDict(from_attributes=True)
