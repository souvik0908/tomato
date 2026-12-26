"""Small helpers shared by tests."""

import uuid

from sqlalchemy import update

from app.db import SessionLocal
from app.orders.models import Order

DELIVERY = {"lat": 22.5800, "lng": 88.3700, "address": "12 Lake Road"}


def unique_email(prefix: str = "user") -> str:
    """Tests share one database, so each test uses its own unique emails."""
    return f"{prefix}-{uuid.uuid4().hex[:10]}@tomato-test.com"


def auth(token: str) -> dict:
    """Authorization header for an access token."""
    return {"Authorization": f"Bearer {token}"}


def order_headers(token: str, key: str | None = None) -> dict:
    """Auth header plus an Idempotency-Key (a fresh one unless given)."""
    return {**auth(token), "Idempotency-Key": key or str(uuid.uuid4())}


def menu_order(restaurant: dict, *quantities: int) -> dict:
    """An order body using the restaurant's seeded menu: quantities[i] of menu item i."""
    items = [
        {"menu_item_id": dish["id"], "quantity": qty}
        for dish, qty in zip(restaurant["menu"], quantities, strict=False)
        if qty
    ]
    return {"restaurant_id": restaurant["id"], "items": items, "delivery": DELIVERY}


async def assign_rider(order_id: str, rider_id: str) -> None:
    """Sets the order's rider directly, standing in for dispatch (built later)."""
    async with SessionLocal() as session:
        await session.execute(
            update(Order)
            .where(Order.id == uuid.UUID(order_id))
            .values(rider_id=uuid.UUID(rider_id))
        )
        await session.commit()
