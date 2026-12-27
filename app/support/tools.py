"""
The support assistant's tools: the ONLY way it learns facts about an order.

All the data is loaded once per question into an OrderSnapshot (a few small
queries), so every tool answers from the same consistent moment and calling
tools costs no extra I/O.

Tools take no arguments: they are bound to the one order the caller is
allowed to see, so the model can't ask about any other order.
"""

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant, User
from app.config import settings
from app.dispatch.models import Offer
from app.orders.models import Order, OrderEvent
from app.orders.state_machine import OrderStatus
from app.riders.service import get_rider_position
from app.support.delays import Delay, classify, load_delay_facts
from app.tracking.eta import eta_seconds


@dataclass
class OrderSnapshot:
    order: Order  # with items loaded
    restaurant_name: str
    restaurant_point: tuple[float, float]
    events: list[OrderEvent]
    offer_counts: dict[str, int]  # offer status -> how many
    rider: dict | None  # {"lat", "lng", "last_seen", "online"} or None
    eta_seconds: int | None
    delay: Delay
    now: datetime

    @property
    def status(self) -> OrderStatus:
        return OrderStatus(self.order.status)


async def load_snapshot(session: AsyncSession, order: Order) -> OrderSnapshot:
    """Reads everything the tools may need about one (already visible) order."""
    now = datetime.now(UTC)
    [facts] = await load_delay_facts(session, [order.id])
    restaurant = (
        await session.execute(
            select(User.name, Restaurant.lat, Restaurant.lng)
            .join(Restaurant, Restaurant.id == User.id)
            .where(User.id == order.restaurant_id)
        )
    ).one()
    events = list(
        await session.scalars(
            select(OrderEvent)
            .where(OrderEvent.order_id == order.id)
            .order_by(OrderEvent.created_at)
        )
    )
    offer_counts = dict(
        (
            await session.execute(
                select(Offer.status, func.count())
                .where(Offer.order_id == order.id)
                .group_by(Offer.status)
            )
        ).all()
    )

    rider = None
    rider_point = None
    if order.rider_id:
        position = await get_rider_position(order.rider_id)
        if position:
            rider_point = (position.lat, position.lng)
            rider = {
                "lat": position.lat,
                "lng": position.lng,
                "last_seen": position.last_seen,
                "online": time.time() - position.last_seen.timestamp()
                <= settings.rider_offline_seconds,
            }

    restaurant_point = (restaurant.lat, restaurant.lng)
    delivery_point = (order.delivery_lat, order.delivery_lng)
    return OrderSnapshot(
        order=order,
        restaurant_name=restaurant.name,
        restaurant_point=restaurant_point,
        events=events,
        offer_counts=offer_counts,
        rider=rider,
        eta_seconds=eta_seconds(facts.status, rider_point, restaurant_point, delivery_point),
        delay=classify(facts, now),
        now=now,
    )


# ---------- The tools ----------

def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def get_order_status(snap: OrderSnapshot) -> dict:
    order = snap.order
    return {
        "order_id": str(order.id),
        "status": order.status,
        "payment_status": order.payment_status,
        "restaurant": snap.restaurant_name,
        "items": [{"name": i.name, "quantity": i.quantity} for i in order.items],
        "total": float(order.total),
        "delivery_address": order.delivery_address,
        "placed_at": _iso(order.created_at),
        "rider_assigned": order.rider_id is not None,
        "cancel_reason": order.cancel_reason,
        "current_time": _iso(snap.now),
    }


def get_rider_location(snap: OrderSnapshot) -> dict:
    if snap.order.rider_id is None:
        return {"rider_assigned": False, "eta_seconds": None}
    if snap.rider is None:
        return {"rider_assigned": True, "location_known": False, "eta_seconds": None}
    return {
        "rider_assigned": True,
        "location_known": True,
        "lat": snap.rider["lat"],
        "lng": snap.rider["lng"],
        "last_seen": _iso(snap.rider["last_seen"]),
        "online": snap.rider["online"],
        "eta_seconds": snap.eta_seconds,
        "eta_covers": (
            "rider to customer" if snap.status == OrderStatus.PICKED_UP
            else "rider to restaurant, then to customer"
        ),
    }


def get_order_timeline(snap: OrderSnapshot) -> dict:
    return {
        "status_changes": [
            {"status": e.to_status, "at": _iso(e.created_at), "by": e.actor_role,
             "reason": e.reason}
            for e in snap.events
        ],
        "paid_at": _iso(snap.order.paid_at),
        "rider_offers": snap.offer_counts,
        "current_time": _iso(snap.now),
    }


def classify_delay(snap: OrderSnapshot) -> dict:
    d = snap.delay
    return {
        "late": d.late,
        "reason": d.reason,
        "stage": d.stage,
        "minutes_in_stage": d.minutes_in_stage,
        "limit_minutes": d.limit_minutes,
    }


TOOLS = {
    "get_order_status": get_order_status,
    "get_rider_location": get_rider_location,
    "get_order_timeline": get_order_timeline,
    "classify_delay": classify_delay,
}

_NO_ARGS = {"type": "object", "properties": {}, "additionalProperties": False}

# The tool list in the OpenAI "function calling" format.
TOOL_SPECS = [
    {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": _NO_ARGS},
    }
    for name, description in (
        ("get_order_status",
         "Current status and payment status of the order, the restaurant, items, total, "
         "delivery address, when it was placed, whether a rider is assigned, and the current "
         "time. Status is one of PLACED, ACCEPTED, READY, PICKED_UP, DELIVERED, CANCELLED."),
        ("get_rider_location",
         "The assigned rider's last known position, when it was last seen, whether the rider "
         "is online, and eta_seconds: estimated seconds until the food reaches the customer."),
        ("get_order_timeline",
         "Every status change with its time and who made it, when it was paid, and how many "
         "riders were offered the order by outcome (ACCEPTED, REJECTED, EXPIRED, ...)."),
        ("classify_delay",
         "Whether the order is late right now: the current stage, minutes spent in it, the "
         "limit for that stage, and a reason code (ON_TIME if within the limit)."),
    )
]


def run_tool(snap: OrderSnapshot, name: str) -> dict:
    tool = TOOLS.get(name)
    if tool is None:
        return {"error": f"Unknown tool {name!r}. Available: {', '.join(TOOLS)}"}
    return tool(snap)
