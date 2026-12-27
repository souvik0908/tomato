"""Unit tests for the batching detour (TEST_CASES.md U9.3)."""

import pytest

from app.dispatch.batching import detour_meters
from tests.helpers import north_of

R = (22.5, 88.3)  # restaurant 1


def at(meters_north: float) -> tuple[float, float]:
    return north_of(*R, meters_north)


def test_detour():  # U9.3
    rider = at(-300)
    # Same restaurant, same customer: nothing extra.
    assert detour_meters(rider, R, at(1000), R, at(1000)) == pytest.approx(0, abs=1)
    # Second customer 200 m further on the same line: 200 m extra.
    assert detour_meters(rider, R, at(1000), R, at(1200)) == pytest.approx(200, abs=1)
    # Second customer 3 km the other way: best is customer 1 first, then 4 km back.
    assert detour_meters(rider, R, at(1000), R, at(-3000)) == pytest.approx(4000, abs=10)
    # The second restaurant 400 m on, customer 2 before customer 1: the shorter drop order wins.
    assert detour_meters(rider, R, at(1000), at(400), at(600)) == pytest.approx(0, abs=1)
