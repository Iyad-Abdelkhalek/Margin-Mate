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
