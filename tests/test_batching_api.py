"""Integration tests for batching (TEST_CASES.md I9.8 to I9.14).

Layout used by every test (distances in meters from restaurant R, northwards
is positive):
    rider A: 300 south of R, already holds order 1 (READY, not picked up)
    rider B: 100 north of R, idle (nearer, so B wins whenever A doesn't match)
    order 1 goes to 1000 north; order 2's drop varies per test
"""

import time
import uuid

import pytest
from sqlalchemy import update

from app.auth.models import Restaurant
from app.config import settings
from app.db import SessionLocal
from app.riders.service import record_ping
from tests.helpers import assign_rider, lonely_spot, north_of, order_headers, pay
from tests.test_dispatch_api import answer, dispatch, load_of, move, offers_of


@pytest.fixture(autouse=True)
def default_batching(monkeypatch):
    """The .env.example defaults, whatever the local .env says."""
    monkeypatch.setattr(settings, "batching_enabled", True)
    monkeypatch.setattr(settings, "batch_pickup_meters", 500)
    monkeypatch.setattr(settings, "batch_max_detour_meters", 1500)


@pytest.fixture
def world(make_actors):
    async def _make(restaurants: int = 1) -> dict:
        lat, lng = lonely_spot()
        actors = await make_actors(riders=2, restaurants=restaurants, customers=1,
                                   near={"lat": lat, "lng": lng})
        r = actors["restaurants"][0]
        actors["A"], actors["B"] = actors["riders"]
        actors["R"] = (r["lat"], r["lng"])
        await ping(actors["A"], north_of(*actors["R"], -300))
        await ping(actors["B"], north_of(*actors["R"], 100))
        return actors

    return _make


async def ping(rider: dict, spot: tuple[float, float], seconds_ago: float = 0) -> None:
    await record_ping(uuid.UUID(rider["id"]), *spot, now=time.time() - seconds_ago)


async def ready_order_to(client, actors: dict, meters_north: float, restaurant: int = 0) -> str:
    """A paid, READY order from restaurant `restaurant`, delivered `meters_north` of R."""
    chosen = actors["restaurants"][restaurant]
    lat, lng = north_of(*actors["R"], meters_north)
    body = {
        "restaurant_id": chosen["id"],
        "items": [{"menu_item_id": chosen["menu"][0]["id"], "quantity": 1}],
        "delivery": {"lat": lat, "lng": lng, "address": "Batch Street"},
    }
    created = await client.post("/api/orders", json=body,
                                headers=order_headers(actors["customers"][0]["token"]))
    order = created.json()
    await pay(client, order)
    for status in ("ACCEPTED", "READY"):
        assert (await move(client, order["id"], chosen["token"], status)).status_code == 200
    return order["id"]


async def a_holds_order_1(client, actors: dict) -> str:
    order_1 = await ready_order_to(client, actors, 1000)
    await assign_rider(order_1, actors["A"]["id"])
    return order_1


# ---------- Tests ----------


async def test_batch_rider_asked_first(client, world):  # I9.8
    actors = await world()
    order_1 = await a_holds_order_1(client, actors)
    order_2 = await ready_order_to(client, actors, 1200)  # drop just past order 1's

    offer = await dispatch(order_2)

    assert str(offer.rider_id) == actors["A"]["id"]  # A, though B is nearer
    assert str(offer.batch_with_order_id) == order_1
    listed = await offers_of(client, actors["A"])
    assert listed[0]["batch_with_order_id"] == order_1
    assert (await answer(client, actors["A"], offer.id)).status_code == 200
    assert await load_of(actors["A"]) == 2


async def test_too_big_a_detour(client, world):  # I9.9
    actors = await world()
    await a_holds_order_1(client, actors)
    order_2 = await ready_order_to(client, actors, -3000)  # the other way: about 4 km extra

    offer = await dispatch(order_2)

    assert str(offer.rider_id) == actors["B"]["id"]
    assert offer.batch_with_order_id is None


async def test_restaurant_too_far_apart(client, world):  # I9.10
    actors = await world(restaurants=2)
    far = north_of(*actors["R"], 800)  # more than BATCH_PICKUP_METERS (500)
    async with SessionLocal() as session:
        await session.execute(
            update(Restaurant)
            .where(Restaurant.id == uuid.UUID(actors["restaurants"][1]["id"]))
            .values(lat=far[0], lng=far[1])
        )
        await session.commit()
    await a_holds_order_1(client, actors)
    order_2 = await ready_order_to(client, actors, 1200, restaurant=1)

    offer = await dispatch(order_2)

    assert str(offer.rider_id) == actors["B"]["id"]


async def test_no_batch_after_pickup(client, world):  # I9.11
    actors = await world()
    order_1 = await a_holds_order_1(client, actors)
    assert (await move(client, order_1, actors["A"]["token"], "PICKED_UP")).status_code == 200
    order_2 = await ready_order_to(client, actors, 1200)

    offer = await dispatch(order_2)

    assert str(offer.rider_id) == actors["B"]["id"]


async def test_busy_rider_without_a_match(client, world, monkeypatch):  # I9.12
    actors = await world()
    await a_holds_order_1(client, actors)
    await ping(actors["B"], north_of(*actors["R"], 100), seconds_ago=120)  # B goes offline
    order_2 = await ready_order_to(client, actors, -3000)

    # Batching on: A is busy and doesn't match, B is offline -> nobody.
    assert await dispatch(order_2) is None

    # Batching off: the nearest rider with room, as before -> A.
    monkeypatch.setattr(settings, "batching_enabled", False)
    offer = await dispatch(order_2)
    assert str(offer.rider_id) == actors["A"]["id"]
    assert offer.batch_with_order_id is None


async def test_rider_with_an_open_offer_gets_no_more(client, world):  # I9.13
    actors = await world()
    await ping(actors["B"], north_of(*actors["R"], 100), seconds_ago=120)  # only A online
    order_1 = await ready_order_to(client, actors, 1000)
    first = await dispatch(order_1)
    assert str(first.rider_id) == actors["A"]["id"]

    # A hasn't answered yet: not idle, and holds no order to batch with.
    order_2 = await ready_order_to(client, actors, 1200)
    assert await dispatch(order_2) is None

    # Once A accepts, order 2 is a batch for A.
    assert (await answer(client, actors["A"], first.id)).status_code == 200
    offer = await dispatch(order_2)
    assert str(offer.rider_id) == actors["A"]["id"]
    assert str(offer.batch_with_order_id) == order_1


async def test_offline_batch_rider_skipped(client, world):  # I9.14
    actors = await world()
    await a_holds_order_1(client, actors)
    await ping(actors["A"], north_of(*actors["R"], -300), seconds_ago=120)
    order_2 = await ready_order_to(client, actors, 1200)

    offer = await dispatch(order_2)

    assert str(offer.rider_id) == actors["B"]["id"]
