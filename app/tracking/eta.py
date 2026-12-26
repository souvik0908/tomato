"""
ETA estimates for live tracking (pure logic, no I/O).

Simple on purpose: straight-line distance, stretched by ETA_ROAD_FACTOR
because roads aren't straight, at an average speed of ETA_SPEED_KMH.
No routing service is called, so it's instant and free, but it ignores
traffic and the actual road layout.

What the ETA covers depends on the order's progress:
- READY with a rider (on the way to the restaurant): rider -> restaurant -> customer.
- PICKED_UP: rider -> customer.
- Anything else (no rider yet, rider position unknown, order finished): None.
"""

from app.config import settings
from app.geo import distance_meters
from app.orders.state_machine import OrderStatus

Point = tuple[float, float]  # (lat, lng)


def travel_seconds(meters: float) -> int:
    """How long a rider takes to cover this straight-line distance."""
    meters_per_second = settings.eta_speed_kmh * 1000 / 3600
    return round(meters * settings.eta_road_factor / meters_per_second)


def eta_seconds(
    status: OrderStatus, rider: Point | None, restaurant: Point, delivery: Point
) -> int | None:
    """Seconds until the food reaches the customer, or None if it can't be estimated."""
    if rider is None:
        return None
    if status == OrderStatus.PICKED_UP:
        return travel_seconds(distance_meters(*rider, *delivery))
    if status == OrderStatus.READY:
        trip = distance_meters(*rider, *restaurant) + distance_meters(*restaurant, *delivery)
        return travel_seconds(trip)
    return None
