"""Tests for surge (TEST_CASES.md U9.4, I9.15 to I9.18).

Riders are placed exactly north of restaurant R. Normal radii: 3, 5, 8 km;
surge radius 13 km; surge area 3 km; ratio 1.5.
"""

import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.models import Restaurant, Rider
from app.config import settings
from app.db import SessionLocal
from app.dispatch.models import Offer, OfferStatus
from app.dispatch.surge import Surge, measure_surge
from app.riders.service import record_ping
from tests.helpers import assign_rider, lonely_spot, north_of
from tests.test_dispatch_api import answer, dispatch, offers_of, ready_order


@pytest.fixture(autouse=True)
def default_surge(monkeypatch):
    """The .env.example defaults, whatever the local .env says."""
    monkeypatch.setattr(settings, "surge_enabled", True)
    monkeypatch.setattr(settings, "surge_area_meters", 3000)
    monkeypatch.setattr(settings, "surge_ratio", 1.5)
    monkeypatch.setattr(settings, "surge_extra_radius_meters", 13000)
    monkeypatch.setattr(settings, "dispatch_radii_meters", [3000, 5000, 8000])


@pytest.fixture
def world(make_actors):
    async def _make(riders: int, restaurants: int = 1) -> dict:
        lat, lng = lonely_spot()
        actors = await make_actors(riders=riders, restaurants=restaurants, customers=1,
                                   near={"lat": lat, "lng": lng})
        r = actors["restaurants"][0]
        actors["R"] = (r["lat"], r["lng"])
        return actors

    return _make


async def put(rider: dict, actors: dict, meters_north: float, seconds_ago: float = 0) -> None:
    spot = north_of(*actors["R"], meters_north)
    await record_ping(uuid.UUID(rider["id"]), *spot, now=time.time() - seconds_ago)


# ---------- Unit ----------


@pytest.mark.parametrize(
    ("waiting", "free", "surging"),
    [(0, 0, False), (1, 0, True), (2, 2, False), (3, 2, True), (4, 3, False), (5, 3, True)],
)
def test_surging(waiting, free, surging):  # U9.4
    assert Surge(waiting, free).surging is surging


# ---------- Integration ----------


async def test_surge_reaches_a_far_rider(client, world):  # I9.15
    actors = await world(riders=1)
    far = actors["riders"][0]
    await put(far, actors, 10_000)  # beyond 8 km, within 13 km
    order_id = await ready_order(client, actors)

    offer = await dispatch(order_id)  # 1 waiting order, no free rider nearby: surging

    assert str(offer.rider_id) == far["id"]
    assert offer.surge is True
    assert (await offers_of(client, far))[0]["surge"] is True


async def test_no_surge_no_far_rider(client, world, monkeypatch):  # I9.16
    actors = await world(riders=2)
    near, far = actors["riders"]
    await put(near, actors, 1000)
    await put(far, actors, 10_000)
    order_id = await ready_order(client, actors)

    # The near rider rejects. 1 waiting order, 1 idle rider nearby: 1 < 1.5, not
    # surging, so the far rider isn't asked; a new round offers it to the near rider again.
    first = await dispatch(order_id)
    assert str(first.rider_id) == near["id"]
    assert (await answer(client, near, first.id, "reject")).status_code == 200
    again = await dispatch(order_id)
    assert str(again.rider_id) == near["id"]
    assert again.round == 2 and again.surge is False

    # With surge off, a far rider is never asked.
    lone = await world(riders=1)
    await put(lone["riders"][0], lone, 10_000)
    monkeypatch.setattr(settings, "surge_enabled", False)
    assert await dispatch(await ready_order(client, lone)) is None


async def test_beyond_the_surge_radius(client, world):  # I9.17
    actors = await world(riders=1)
    await put(actors["riders"][0], actors, 15_000)
    assert await dispatch(await ready_order(client, actors)) is None


async def test_measure_surge_counts(client, world):  # I9.18
    actors = await world(riders=6, restaurants=2)
    idle_1, idle_2, busy, offered, far_idle, offline = actors["riders"]
    for rider, meters in ((idle_1, 500), (idle_2, 2500), (busy, 1000), (offered, 1500)):
        await put(rider, actors, meters)
    await put(far_idle, actors, 5000)  # outside the 3 km area
    await put(offline, actors, 200, seconds_ago=120)

    # Restaurant 2 is 4 km away: its waiting orders are outside the area.
    far_spot = north_of(*actors["R"], -4000)
    async with SessionLocal() as session:
        await session.execute(
            update(Restaurant)
            .where(Restaurant.id == uuid.UUID(actors["restaurants"][1]["id"]))
            .values(lat=far_spot[0], lng=far_spot[1])
        )
        await session.execute(
            update(Rider).where(Rider.id == uuid.UUID(busy["id"])).values(active_load=1)
        )
        await session.commit()

    waiting = [await ready_order(client, actors) for _ in range(3)]
    assigned = await ready_order(client, actors)
    await assign_rider(assigned, busy["id"])  # has a rider: not waiting
    other = {**actors, "restaurants": [actors["restaurants"][1]]}
    await ready_order(client, other)  # waiting, but 4 km away

    async with SessionLocal() as session:
        expires = await session.scalar(select(func.now())) + timedelta(seconds=60)
        session.add(Offer(id=uuid.uuid4(), order_id=uuid.UUID(waiting[0]),
                          rider_id=uuid.UUID(offered["id"]), status=OfferStatus.PENDING,
                          round=1, distance_meters=1500, expires_at=expires))
        await session.commit()

    async with SessionLocal() as session:
        surge = await measure_surge(session, actors["R"])

    assert (surge.waiting, surge.free) == (3, 2)  # 3 >= 1.5 x 2
    assert surge.surging
