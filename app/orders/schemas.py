"""Request and response shapes for order endpoints."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.auth.schemas import Latitude, Longitude
from app.money import Money, Price, round_money
from app.orders.models import Order, PaymentStatus
from app.orders.state_machine import OrderStatus

# ---------- Requests ----------

Quantity = Field(ge=1, le=50, description="How many of this item")


class MenuItemLine(BaseModel):
    """An item from the restaurant's menu. The price comes from the menu."""

    model_config = ConfigDict(extra="forbid")

    menu_item_id: uuid.UUID
    quantity: int = Quantity


class CustomItemLine(BaseModel):
    """A free-form item with its own price (for restaurants without a menu)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    quantity: int = Quantity
    unit_price: Price


class DeliveryIn(BaseModel):
    lat: Latitude
    lng: Longitude
    address: str = Field(min_length=1, max_length=500)


class OrderCreate(BaseModel):
    restaurant_id: uuid.UUID
    items: list[MenuItemLine | CustomItemLine] = Field(min_length=1, max_length=50)
    delivery: DeliveryIn

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "restaurant_id": "6f1c2d1e-8a4b-4c1f-9a77-1d2e3f4a5b6c",
                "items": [
                    {"menu_item_id": "0b7e5a9c-3d2f-4e1a-8c6b-5a4d3c2b1a0f", "quantity": 2},
                    {"name": "Extra raita", "quantity": 1, "unit_price": 30},
                ],
                "delivery": {"lat": 22.5726, "lng": 88.3639, "address": "12 Lake Road"},
            }
        }
    )


class StatusChange(BaseModel):
    status: OrderStatus
    reason: str | None = Field(None, max_length=500, description="Optional, e.g. why cancelled")


# ---------- Responses ----------

class OrderItemOut(BaseModel):
    menu_item_id: uuid.UUID | None
    name: str
    unit_price: Money
    quantity: int
    line_total: Money


class DeliveryOut(BaseModel):
    lat: float
    lng: float
    address: str


class OrderOut(BaseModel):
    id: uuid.UUID
    status: OrderStatus
    total: Money
    payment_status: PaymentStatus = Field(
        description="`PAID` once the payment webhook confirms it. Needed before ACCEPTED."
    )
    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    rider_id: uuid.UUID | None
    items: list[OrderItemOut]
    delivery: DeliveryOut
    cancel_reason: str | None
    created_at: datetime
    updated_at: datetime


def order_out(order: Order) -> OrderOut:
    """Converts an Order (with its items loaded) into the API response shape."""
    return OrderOut(
        id=order.id,
        status=order.status,
        total=order.total,
        payment_status=order.payment_status,
        customer_id=order.customer_id,
        restaurant_id=order.restaurant_id,
        rider_id=order.rider_id,
        items=[
            OrderItemOut(
                menu_item_id=item.menu_item_id,
                name=item.name,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=round_money(item.unit_price * Decimal(item.quantity)),
            )
            for item in order.items
        ],
        delivery=DeliveryOut(
            lat=order.delivery_lat, lng=order.delivery_lng, address=order.delivery_address
        ),
        cancel_reason=order.cancel_reason,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )
