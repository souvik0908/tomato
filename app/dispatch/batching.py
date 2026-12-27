"""
Batching (bonus): two orders on one route for one rider.

A rider can take a second order on the way when:
- they hold exactly one order and haven't picked it up yet (still heading to
  its restaurant), have room for another, and no open offer
- the new order's restaurant is within BATCH_PICKUP_METERS of their order's
  restaurant
- the new order adds at most BATCH_MAX_DETOUR_METERS to their trip

The trip, in straight lines:
    before:  rider -> restaurant 1 -> customer 1
    after:   rider -> restaurant 1 -> restaurant 2 -> both customers (in the
             shorter of the two orders)
    detour = after - before

Dispatch offers the order to the rider with the smallest detour first, before
any idle rider (see app/dispatch/service.py).
"""

import math
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant, Rider
from app.config import settings
from app.geo import METERS_PER_DEGREE_LAT, distance_meters
from app.orders.models import Order
from app.orders.state_machine import OrderStatus
from app.riders.service import get_rider_position

Point = tuple[float, float]


@dataclass
class BatchMatch:
    rider_id: uuid.UUID
    held_order_id: uuid.UUID  # the order the rider already has
    distance_meters: float  # rider to the new order's restaurant
    detour_meters: float


def _d(a: Point, b: Point) -> float:
    return distance_meters(a[0], a[1], b[0], b[1])


def detour_meters(
    rider: Point, pickup1: Point, drop1: Point, pickup2: Point, drop2: Point
) -> float:
    """How much longer the rider's trip gets by adding order 2 (straight lines)."""
    before = _d(rider, pickup1) + _d(pickup1, drop1)
    drops = min(_d(pickup2, drop1) + _d(drop1, drop2), _d(pickup2, drop2) + _d(drop2, drop1))
    after = _d(rider, pickup1) + _d(pickup1, pickup2) + drops
    return after - before


async def find_batch_matches(
    session: AsyncSession, order_id: uuid.UUID, pickup: Point, drop: Point
) -> list[BatchMatch]:
    """Online riders who could take this order on the way, smallest detour first.
    Only a shortlist: the offer itself re-checks the rider inside a locked transaction."""
    reach = settings.batch_pickup_meters
    lat_margin = reach / METERS_PER_DEGREE_LAT
    lng_margin = reach / (METERS_PER_DEGREE_LAT * max(math.cos(math.radians(pickup[0])), 0.01))

    # Orders assigned to a rider but not picked up, from restaurants in a box
    # around this one (the exact distance is checked below).
    rows = (
        await session.execute(
            select(
                Order.id, Order.rider_id, Order.delivery_lat, Order.delivery_lng,
                Restaurant.lat, Restaurant.lng,
            )
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .join(Rider, Rider.id == Order.rider_id)
            .where(
                Order.status == OrderStatus.READY,
                Order.id != order_id,
                Rider.active_load == 1,
                Rider.capacity >= 2,
                Restaurant.lat.between(pickup[0] - lat_margin, pickup[0] + lat_margin),
                Restaurant.lng.between(pickup[1] - lng_margin, pickup[1] + lng_margin),
            )
        )
    ).all()
    await session.commit()  # end the read-only transaction

    online_since = time.time() - settings.rider_offline_seconds
    matches = []
    for row in rows:
        pickup1 = (row.lat, row.lng)
        if _d(pickup, pickup1) > reach:
            continue
        position = await get_rider_position(row.rider_id)
        if position is None or position.last_seen.timestamp() < online_since:
            continue
        rider = (position.lat, position.lng)
        detour = detour_meters(rider, pickup1, (row.delivery_lat, row.delivery_lng), pickup, drop)
        if detour <= settings.batch_max_detour_meters:
            matches.append(BatchMatch(row.rider_id, row.id, _d(rider, pickup), detour))
    return sorted(matches, key=lambda m: m.detour_meters)
