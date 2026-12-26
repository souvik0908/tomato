"""
Live order tracking (M5): the event stream behind GET /api/orders/{id}/track.

Flow for one viewer:
1. Subscribe to the order's Redis channel (order:<id>:events) FIRST, then read
   the order from Postgres. A change made in between arrives as a message,
   so nothing is missed. The database is read once and released.
2. If a rider is assigned, also subscribe to their location channel
   (rider:<id>:location, published by every ping).
3. Send a `snapshot`: status, rider, last known rider position, ETA.
4. Then forward changes as they happen:
   - order channel -> `status` event (following the new rider if one was assigned)
   - rider channel -> `location` event with a fresh ETA
   - nothing for TRACK_HEARTBEAT_SECONDS -> a heartbeat comment
5. Stop after DELIVERED or CANCELLED, or when the viewer disconnects.

Each open stream holds one Redis connection and no database connection.
"""

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from redis.asyncio.client import PubSub

from app.auth.models import Restaurant
from app.auth.security import TokenUser
from app.config import settings
from app.db import SessionLocal
from app.orders.service import get_visible_order
from app.orders.state_machine import OrderStatus
from app.redis_client import redis
from app.riders.service import get_rider_position, location_channel
from app.tracking.eta import Point, eta_seconds
from app.tracking.events import order_channel

FINAL = {OrderStatus.DELIVERED, OrderStatus.CANCELLED}
HEARTBEAT = ": heartbeat\n\n"

# How far along an order is. Statuses only move forward, so a message with a
# lower step than what we already know is an old one and is skipped.
_STEP = {
    OrderStatus.PLACED: 0,
    OrderStatus.ACCEPTED: 1,
    OrderStatus.READY: 2,
    OrderStatus.PICKED_UP: 3,
    OrderStatus.DELIVERED: 4,
    OrderStatus.CANCELLED: 4,
}


@dataclass
class _Tracked:
    """What one stream currently knows about its order."""

    order_id: uuid.UUID
    status: OrderStatus
    rider_id: uuid.UUID | None
    restaurant: Point
    delivery: Point
    rider_at: dict | None = None  # last known rider position: {"lat", "lng", "at"}

    def eta(self) -> int | None:
        rider = (self.rider_at["lat"], self.rider_at["lng"]) if self.rider_at else None
        return eta_seconds(self.status, rider, self.restaurant, self.delivery)

    def is_old_news(self, status: OrderStatus, rider_id: uuid.UUID | None) -> bool:
        """True if this update is already known or older than what we know.
        (A rider, once assigned, is never removed, so losing one means it's old.)"""
        if _STEP[status] != _STEP[self.status]:
            return _STEP[status] < _STEP[self.status]
        return rider_id == self.rider_id or rider_id is None


def sse(event: str, data: dict) -> str:
    """One Server-Sent Event in wire format."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def start_tracking(user: TokenUser, order_id: uuid.UUID) -> AsyncIterator[str]:
    """Checks access and prepares the stream.

    Raises 404 before anything is sent if the user may not see the order, so
    errors keep the normal JSON format. Returns the event stream.
    """
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(order_channel(order_id))
        tracked = await _load(user, order_id)
    except BaseException:
        await pubsub.aclose()
        raise
    return _stream(pubsub, tracked)


async def _load(user: TokenUser, order_id: uuid.UUID) -> _Tracked:
    # Its own short session: a stream can stay open for an hour and must not
    # hold a database connection all that time.
    async with SessionLocal() as session:
        order = await get_visible_order(session, user, order_id)
        restaurant = await session.get(Restaurant, order.restaurant_id)
    return _Tracked(
        order_id=order.id,
        status=OrderStatus(order.status),
        rider_id=order.rider_id,
        restaurant=(restaurant.lat, restaurant.lng),
        delivery=(order.delivery_lat, order.delivery_lng),
    )


async def _stream(pubsub: PubSub, tracked: _Tracked) -> AsyncIterator[str]:
    try:
        await _follow_rider(pubsub, tracked, previous=None)
        yield sse("snapshot", {
            "order_id": str(tracked.order_id),
            "status": tracked.status,
            "rider_id": str(tracked.rider_id) if tracked.rider_id else None,
            "rider_location": tracked.rider_at,
            "eta_seconds": tracked.eta(),
        })
        if tracked.status in FINAL:
            return

        orders = order_channel(tracked.order_id)
        while True:
            message = await pubsub.get_message(timeout=settings.track_heartbeat_seconds)
            if message is None:
                yield HEARTBEAT
                continue
            if message["type"] != "message":  # (un)subscribe confirmations, not data
                continue

            data = json.loads(message["data"])
            if message["channel"] == orders:
                event = await _apply_order_update(pubsub, tracked, data)
                if event:
                    yield event
                if tracked.status in FINAL:
                    return
            elif tracked.rider_id and message["channel"] == location_channel(tracked.rider_id):
                tracked.rider_at = {"lat": data["lat"], "lng": data["lng"], "at": data["at"]}
                yield sse("location", {
                    "order_id": str(tracked.order_id),
                    "rider_id": str(tracked.rider_id),
                    **tracked.rider_at,
                    "eta_seconds": tracked.eta(),
                })
    finally:
        # Also runs when the viewer disconnects (the server cancels the stream).
        await pubsub.aclose()


async def _apply_order_update(pubsub: PubSub, tracked: _Tracked, data: dict) -> str | None:
    """Applies a status/rider change. Returns the `status` event, or None if it's old news."""
    status = OrderStatus(data["status"])
    rider_id = uuid.UUID(data["rider_id"]) if data["rider_id"] else None
    if tracked.is_old_news(status, rider_id):
        return None

    tracked.status = status
    if rider_id != tracked.rider_id:
        previous, tracked.rider_id = tracked.rider_id, rider_id
        await _follow_rider(pubsub, tracked, previous)
    return sse("status", {
        "order_id": str(tracked.order_id),
        "status": status,
        "rider_id": str(rider_id) if rider_id else None,
        "eta_seconds": tracked.eta(),
    })


async def _follow_rider(pubsub: PubSub, tracked: _Tracked, previous: uuid.UUID | None) -> None:
    """Listens to the current rider's pings (and stops listening to the previous
    rider's), then loads their last known position so the ETA is right away."""
    if previous:
        await pubsub.unsubscribe(location_channel(previous))
    tracked.rider_at = None
    if tracked.rider_id is None:
        return
    await pubsub.subscribe(location_channel(tracked.rider_id))
    position = await get_rider_position(tracked.rider_id)
    if position:
        tracked.rider_at = {
            "lat": position.lat,
            "lng": position.lng,
            "at": position.last_seen.isoformat(),
        }
