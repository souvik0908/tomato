"""
Surge (bonus): when an area has more waiting orders than free riders, search wider.

Measured around an order's restaurant, within SURGE_AREA_METERS (3 km):
    waiting = READY orders without a rider
    free    = online idle riders (no orders, no open offer)
The area is surging when waiting >= SURGE_RATIO x free (1.5 by default), e.g.
3 waiting orders and 2 free riders, or any waiting order and no free rider.

Effect: if no rider is found within the normal radii (3, 5, 8 km), dispatch
also searches SURGE_EXTRA_RADIUS_METERS (13 km). Offers found that way are
marked `surge`. Nothing else changes (no prices, no ETA factor).

Measured only when the normal search found nobody, so quiet times cost nothing.
"""

import math
import uuid
from dataclasses import dataclass

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant, Rider
from app.config import settings
from app.dispatch.models import Offer, OfferStatus
from app.geo import METERS_PER_DEGREE_LAT, distance_meters
from app.orders.models import Order
from app.orders.state_machine import OrderStatus
from app.riders.service import find_online_riders_near

Point = tuple[float, float]


@dataclass
class Surge:
    waiting: int
    free: int

    @property
    def surging(self) -> bool:
        return self.waiting > 0 and self.waiting >= settings.surge_ratio * self.free


async def measure_surge(session: AsyncSession, pickup: Point) -> Surge:
    area = settings.surge_area_meters
    lat_margin = area / METERS_PER_DEGREE_LAT
    lng_margin = area / (METERS_PER_DEGREE_LAT * max(math.cos(math.radians(pickup[0])), 0.01))

    # Demand: READY orders without a rider, from restaurants in a box around
    # the pickup (the exact distance is checked below).
    restaurants = (
        await session.execute(
            select(Restaurant.lat, Restaurant.lng)
            .join(Order, Order.restaurant_id == Restaurant.id)
            .where(
                Order.status == OrderStatus.READY,
                Order.rider_id.is_(None),
                Restaurant.lat.between(pickup[0] - lat_margin, pickup[0] + lat_margin),
                Restaurant.lng.between(pickup[1] - lng_margin, pickup[1] + lng_margin),
            )
        )
    ).all()
    waiting = sum(1 for r in restaurants if distance_meters(*pickup, r.lat, r.lng) <= area)

    # Supply: online riders in the area who are idle.
    nearby: list[uuid.UUID] = [r.rider_id for r in await find_online_riders_near(*pickup, area)]
    free = 0
    if nearby:
        free = await session.scalar(
            select(func.count()).where(
                Rider.id.in_(nearby),
                Rider.active_load == 0,
                ~exists().where(
                    Offer.rider_id == Rider.id,
                    Offer.status == OfferStatus.PENDING,
                    Offer.expires_at > func.now(),
                ),
            )
        )
    await session.commit()  # end the read-only transaction
    return Surge(waiting, free)
