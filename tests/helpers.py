"""Small helpers shared by tests."""

import json
import random
import uuid

from sqlalchemy import update

from app.auth.models import Rider
from app.config import settings
from app.db import SessionLocal
from app.geo import METERS_PER_DEGREE_LAT
from app.orders.models import Order
from app.payments.signature import signature_header

DELIVERY = {"lat": 22.5800, "lng": 88.3700, "address": "12 Lake Road"}


def lonely_spot() -> tuple[float, float]:
    """A random spot on the map. Redis is shared by all tests in a run, so tests
    that search for nearby riders use their own spot to avoid seeing others'."""
    return random.uniform(-60, 60), random.uniform(-179, 179)


def north_of(lat: float, lng: float, meters: float) -> tuple[float, float]:
    """The point `meters` north of (lat, lng)."""
    return lat + meters / METERS_PER_DEGREE_LAT, lng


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


def payment_event(order_id: str, amount, event_id: str | None = None, **overrides) -> dict:
    """A payment.succeeded event in the format the brief defines."""
    return {
        "id": event_id or f"evt_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        "data": {"order_id": order_id, "amount": amount},
        **overrides,
    }


async def send_webhook(client, event: dict, secret: str | None = None, timestamp=None):
    """Sends an event signed like the payment provider would (over the exact raw bytes)."""
    body = json.dumps(event).encode()
    header = signature_header(secret or settings.webhook_secret, body, timestamp)
    return await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": header},
    )


async def pay(client, order: dict) -> None:
    """Pays for an order through the real webhook, so it can be accepted."""
    response = await send_webhook(client, payment_event(order["id"], order["total"]))
    assert response.status_code == 200, response.text


async def assign_rider(order_id: str, rider_id: str) -> None:
    """Sets the order's rider directly (and counts it in their load), skipping
    dispatch, for tests that are about something else."""
    async with SessionLocal() as session:
        await session.execute(
            update(Order)
            .where(Order.id == uuid.UUID(order_id))
            .values(rider_id=uuid.UUID(rider_id))
        )
        await session.execute(
            update(Rider)
            .where(Rider.id == uuid.UUID(rider_id))
            .values(active_load=Rider.active_load + 1)
        )
        await session.commit()
