"""Unit tests for live tracking logic (TEST_CASES.md U6.1 to U6.6). No I/O."""

import json
import uuid

import pytest

from app.config import settings
from app.geo import distance_meters
from app.orders.state_machine import OrderStatus
from app.tracking.eta import eta_seconds, travel_seconds
from app.tracking.service import _Tracked, sse
from tests.helpers import north_of

RESTAURANT = (22.5726, 88.3639)
DELIVERY = north_of(*RESTAURANT, 2000)
RIDER = north_of(*RESTAURANT, -1000)  # 1 km south of the restaurant


@pytest.fixture(autouse=True)
def eta_settings(monkeypatch):
    monkeypatch.setattr(settings, "eta_speed_kmh", 20)
    monkeypatch.setattr(settings, "eta_road_factor", 1.3)


def test_travel_seconds():  # U6.1
    # 1000 m x 1.3 = 1300 m at 20 km/h (5.556 m/s) = 234 s
    assert travel_seconds(1000) == 234
    assert travel_seconds(0) == 0


def test_eta_before_pickup_covers_both_legs():  # U6.2
    legs = distance_meters(*RIDER, *RESTAURANT) + distance_meters(*RESTAURANT, *DELIVERY)
    assert eta_seconds(OrderStatus.READY, RIDER, RESTAURANT, DELIVERY) == travel_seconds(legs)


def test_eta_after_pickup_is_rider_to_customer():  # U6.3
    direct = distance_meters(*RIDER, *DELIVERY)
    assert eta_seconds(OrderStatus.PICKED_UP, RIDER, RESTAURANT, DELIVERY) == travel_seconds(direct)


@pytest.mark.parametrize(
    ("status", "rider"),
    [
        (OrderStatus.READY, None),  # rider position unknown
        (OrderStatus.PLACED, RIDER),
        (OrderStatus.ACCEPTED, RIDER),
        (OrderStatus.DELIVERED, RIDER),
        (OrderStatus.CANCELLED, RIDER),
    ],
)
def test_no_eta_without_rider_or_when_finished(status, rider):  # U6.4
    assert eta_seconds(status, rider, RESTAURANT, DELIVERY) is None


def test_sse_wire_format():  # U6.5
    assert sse("status", {"a": 1}) == 'event: status\ndata: {"a": 1}\n\n'
    assert json.loads(sse("x", {"s": OrderStatus.READY}).split("data: ")[1]) == {"s": "READY"}


RIDER_A, RIDER_B = uuid.uuid4(), uuid.uuid4()


@pytest.mark.parametrize(
    ("known", "incoming", "old"),
    [
        ((OrderStatus.ACCEPTED, None), (OrderStatus.ACCEPTED, None), True),  # duplicate
        ((OrderStatus.ACCEPTED, None), (OrderStatus.PLACED, None), True),  # went backwards
        ((OrderStatus.READY, RIDER_A), (OrderStatus.READY, None), True),  # before assignment
        ((OrderStatus.ACCEPTED, None), (OrderStatus.READY, None), False),
        ((OrderStatus.READY, None), (OrderStatus.READY, RIDER_A), False),  # rider assigned
        ((OrderStatus.READY, RIDER_A), (OrderStatus.CANCELLED, RIDER_A), False),
    ],
)
def test_old_updates_are_recognised(known, incoming, old):  # U6.6
    tracked = _Tracked(uuid.uuid4(), known[0], known[1], RESTAURANT, DELIVERY)
    assert tracked.is_old_news(*incoming) is old
