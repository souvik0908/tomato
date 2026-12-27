"""
Delay classification (M7): is an order late right now, and why?

Every active order is in exactly one stage, and each stage has a time limit
(set in .env). If the order has been in its stage longer than the limit, it's
late, and the stage tells us why:

    Stage             Starts when                 Limit                  Reason if over
    payment           order placed (unpaid)       DELAY_PAYMENT_MINUTES  PAYMENT_PENDING
    restaurant_accept payment received            DELAY_ACCEPT_MINUTES   RESTAURANT_SLOW_TO_ACCEPT
    cooking           restaurant accepted         DELAY_COOKING_MINUTES  KITCHEN_SLOW
    finding_rider     food READY, no rider yet    DELAY_ASSIGN_MINUTES   NO_RIDER_AVAILABLE, or
                                                                         RIDER_OFFERS_DECLINED if
                                                                         riders let offers lapse
    pickup            a rider accepted            DELAY_PICKUP_MINUTES   RIDER_SLOW_TO_PICKUP
    delivery          rider picked up             trip ETA + slack       DELIVERY_SLOW

In the pickup and delivery stages, a late order whose rider has stopped
pinging gets RIDER_OFFLINE instead. Orders within their limit are ON_TIME.
Finished orders (DELIVERED, CANCELLED) aren't classified.

classify() is pure logic. load_delay_facts() gathers its inputs for one order
or for all active orders in a single query (used by the admin delays list).
"""

import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant
from app.config import settings
from app.dispatch.models import Offer, OfferStatus
from app.geo import distance_meters
from app.orders.models import Order, OrderEvent, PaymentStatus
from app.orders.state_machine import OrderStatus
from app.redis_client import redis
from app.riders.service import LAST_SEEN_KEY
from app.tracking.eta import travel_seconds

FINAL = {OrderStatus.DELIVERED, OrderStatus.CANCELLED}


class DelayReason(StrEnum):
    ON_TIME = "ON_TIME"
    PAYMENT_PENDING = "PAYMENT_PENDING"
    RESTAURANT_SLOW_TO_ACCEPT = "RESTAURANT_SLOW_TO_ACCEPT"
    KITCHEN_SLOW = "KITCHEN_SLOW"
    NO_RIDER_AVAILABLE = "NO_RIDER_AVAILABLE"
    RIDER_OFFERS_DECLINED = "RIDER_OFFERS_DECLINED"
    RIDER_SLOW_TO_PICKUP = "RIDER_SLOW_TO_PICKUP"
    DELIVERY_SLOW = "DELIVERY_SLOW"
    RIDER_OFFLINE = "RIDER_OFFLINE"


@dataclass
class DelayFacts:
    """Everything the classifier needs about one order."""

    order_id: uuid.UUID
    status: OrderStatus
    payment_status: str
    restaurant_id: uuid.UUID
    rider_id: uuid.UUID | None
    created_at: datetime
    paid_at: datetime | None
    status_since: datetime  # when the order entered its current status
    assigned_at: datetime | None  # when the rider accepted
    declined_offers: int  # offers riders rejected or let expire
    rider_online: bool
    trip_meters: float  # restaurant to customer, straight line


@dataclass
class Delay:
    late: bool
    reason: DelayReason | None  # None for finished orders
    stage: str | None
    minutes_in_stage: float | None
    limit_minutes: float | None

    @property
    def minutes_over(self) -> float:
        if self.minutes_in_stage is None or self.limit_minutes is None:
            return 0
        return self.minutes_in_stage - self.limit_minutes


def classify(facts: DelayFacts, now: datetime) -> Delay:
    if facts.status in FINAL:
        return Delay(late=False, reason=None, stage=None, minutes_in_stage=None, limit_minutes=None)

    stage, since, limit, reason_if_late = _current_stage(facts)
    minutes = (now - since).total_seconds() / 60
    late = minutes > limit
    return Delay(
        late=late,
        reason=reason_if_late if late else DelayReason.ON_TIME,
        stage=stage,
        minutes_in_stage=round(minutes, 1),
        limit_minutes=round(limit, 1),
    )


def _current_stage(f: DelayFacts) -> tuple[str, datetime, float, DelayReason]:
    """(stage, when it started, limit in minutes, reason if over the limit)."""
    s = settings
    rider_reason = DelayReason.RIDER_OFFLINE if not f.rider_online else None

    if f.status == OrderStatus.PLACED:
        if f.payment_status != PaymentStatus.PAID:
            return "payment", f.created_at, s.delay_payment_minutes, DelayReason.PAYMENT_PENDING
        return (
            "restaurant_accept",
            f.paid_at or f.status_since,
            s.delay_accept_minutes,
            DelayReason.RESTAURANT_SLOW_TO_ACCEPT,
        )
    if f.status == OrderStatus.ACCEPTED:
        return "cooking", f.status_since, s.delay_cooking_minutes, DelayReason.KITCHEN_SLOW
    if f.status == OrderStatus.READY and f.rider_id is None:
        reason = (
            DelayReason.RIDER_OFFERS_DECLINED if f.declined_offers
            else DelayReason.NO_RIDER_AVAILABLE
        )
        return "finding_rider", f.status_since, s.delay_assign_minutes, reason
    if f.status == OrderStatus.READY:
        return (
            "pickup",
            f.assigned_at or f.status_since,
            s.delay_pickup_minutes,
            rider_reason or DelayReason.RIDER_SLOW_TO_PICKUP,
        )
    # PICKED_UP
    limit = travel_seconds(f.trip_meters) / 60 + s.delay_delivery_slack_minutes
    return "delivery", f.status_since, limit, rider_reason or DelayReason.DELIVERY_SLOW


async def load_delay_facts(
    session: AsyncSession, order_ids: list[uuid.UUID] | None = None
) -> list[DelayFacts]:
    """Facts for the given orders, or for every active order if none are given.
    One SQL query (per-order details come from indexed subqueries) plus one
    Redis call for the riders' last pings."""
    status_since = (
        select(func.max(OrderEvent.created_at))
        .where(OrderEvent.order_id == Order.id, OrderEvent.to_status == Order.status)
        .scalar_subquery()
    )
    assigned_at = (
        select(func.max(Offer.responded_at))
        .where(Offer.order_id == Order.id, Offer.status == OfferStatus.ACCEPTED)
        .scalar_subquery()
    )
    declined = (
        select(func.count())
        .where(
            Offer.order_id == Order.id,
            Offer.status.in_([OfferStatus.REJECTED, OfferStatus.EXPIRED]),
        )
        .scalar_subquery()
    )
    query = select(
        Order, Restaurant.lat, Restaurant.lng,
        status_since.label("status_since"),
        assigned_at.label("assigned_at"),
        declined.label("declined"),
    ).join(Restaurant, Restaurant.id == Order.restaurant_id)
    if order_ids is None:
        query = query.where(Order.status.not_in(list(FINAL)))
    else:
        query = query.where(Order.id.in_(order_ids))
    rows = (await session.execute(query)).all()

    online = await _riders_online([row.Order.rider_id for row in rows if row.Order.rider_id])
    return [
        DelayFacts(
            order_id=row.Order.id,
            status=OrderStatus(row.Order.status),
            payment_status=row.Order.payment_status,
            restaurant_id=row.Order.restaurant_id,
            rider_id=row.Order.rider_id,
            created_at=row.Order.created_at,
            paid_at=row.Order.paid_at,
            status_since=row.status_since or row.Order.updated_at,
            assigned_at=row.assigned_at,
            declined_offers=row.declined,
            rider_online=online.get(row.Order.rider_id, False),
            trip_meters=distance_meters(
                row.lat, row.lng, row.Order.delivery_lat, row.Order.delivery_lng
            ),
        )
        for row in rows
    ]


async def _riders_online(rider_ids: list[uuid.UUID]) -> dict[uuid.UUID, bool]:
    if not rider_ids:
        return {}
    seen = await redis.zmscore(LAST_SEEN_KEY, [str(r) for r in rider_ids])
    cutoff = time.time() - settings.rider_offline_seconds
    return {
        rider: score is not None and score >= cutoff
        for rider, score in zip(rider_ids, seen, strict=True)
    }
