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
