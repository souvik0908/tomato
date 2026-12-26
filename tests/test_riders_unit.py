"""Unit tests for rider location validation and geo helpers (TEST_CASES.md U4.1, U4.2)."""

import pytest
from pydantic import ValidationError

from app.geo import random_point_near
from app.riders.schemas import LocationPing


@pytest.mark.parametrize(
    "body",
    [
        {"lat": 85.06, "lng": 10},
        {"lat": -85.06, "lng": 10},
        {"lat": 10, "lng": 181},
        {"lat": 10},
    ],
    ids=["lat-too-north", "lat-too-south", "lng-too-big", "missing-lng"],
)
def test_bad_pings_are_rejected(body):  # U4.1
    with pytest.raises(ValidationError):
        LocationPing(**body)


def test_extra_ping_fields_are_ignored():  # U4.1
    ping = LocationPing(lat=22.5, lng=88.3, heading=90, speed=4.2)
    assert ping.model_dump() == {"lat": 22.5, "lng": 88.3}


def test_random_point_wraps_longitude():  # U4.2
    for _ in range(200):
        _, lng = random_point_near(0, 179.999, 5000)
        assert -180 <= lng <= 180
