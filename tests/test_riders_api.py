"""Integration tests for rider locations (TEST_CASES.md I4.1 to I4.10)."""

import json
import random
import time
import uuid

import pytest

from app.config import settings
from app.geo import METERS_PER_DEGREE_LAT, distance_meters
from app.redis_client import redis
from app.riders.service import (
    GEO_KEY,
    LAST_SEEN_KEY,
    find_online_riders_near,
    location_channel,
    record_ping,
    remove_offline_riders,
)
from tests.helpers import auth


def lonely_spot() -> tuple[float, float]:
    """A random spot, so other tests' riders (also in Redis) aren't nearby."""
    return random.uniform(-60, 60), random.uniform(-179, 179)


def north_of(lat: float, lng: float, meters: float) -> tuple[float, float]:
    return lat + meters / METERS_PER_DEGREE_LAT, lng


async def ping(client, rider: dict, body: dict, as_token: str | None = None):
    return await client.post(
        f"/api/riders/{rider['id']}/location", json=body, headers=auth(as_token or rider["token"])
    )


@pytest.fixture
async def rider(make_actors):
    return (await make_actors(riders=1, restaurants=0, customers=0))["riders"][0]


async def test_rider_sends_location(client, rider):  # I4.1
    lat, lng = lonely_spot()
    response = await ping(client, rider, {"lat": lat, "lng": lng})

    assert response.status_code == 200
    body = response.json()
    assert (body["rider_id"], body["lat"], body["lng"], body["online"]) == (
        rider["id"], lat, lng, True
    )
    assert "last_seen" in body

    [(stored_lng, stored_lat)] = await redis.geopos(GEO_KEY, rider["id"])
    assert distance_meters(lat, lng, stored_lat, stored_lng) < 1  # GEO stores ~0.6 m precision
    assert abs(await redis.zscore(LAST_SEEN_KEY, rider["id"]) - time.time()) < 5


async def test_only_the_rider_themself(client, make_actors, admin_token):  # I4.2
    actors = await make_actors(riders=2, restaurants=1, customers=1)
    rider, other = actors["riders"]
    spot = dict(zip(("lat", "lng"), lonely_spot(), strict=True))

    for token in (other["token"], actors["customers"][0]["token"],
                  actors["restaurants"][0]["token"], admin_token):
        response = await ping(client, rider, spot, as_token=token)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN"

    no_token = await client.post(f"/api/riders/{rider['id']}/location", json=spot)
    assert no_token.status_code == 401


async def test_body_validation(client, rider):  # I4.3
    assert (await ping(client, rider, {"lat": 95, "lng": 10})).status_code == 422
    assert (await ping(client, rider, {"lat": 10})).status_code == 422
    lat, lng = lonely_spot()
    extra = await ping(client, rider, {"lat": lat, "lng": lng, "heading": 90, "speed": 4})
    assert extra.status_code == 200


async def test_nearest_online_riders(client):  # I4.4
    lat, lng = lonely_spot()
    near, mid, far = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await record_ping(far, *north_of(lat, lng, 3000))
    await record_ping(mid, *north_of(lat, lng, 500))
    await record_ping(near, *north_of(lat, lng, 100))

    found = await find_online_riders_near(lat, lng, 1000)

    assert [r.rider_id for r in found] == [near, mid]
    assert abs(found[0].distance_meters - 100) < 2
    assert abs(found[1].distance_meters - 500) < 5


async def test_offline_after_silence(client):  # I4.5
    lat, lng = lonely_spot()
    now = time.time()
    limit = settings.rider_offline_seconds
    just_in_time, too_late = uuid.uuid4(), uuid.uuid4()
    await record_ping(just_in_time, lat, lng, now=now - limit)
    await record_ping(too_late, lat, lng, now=now - limit - 1)

    found = await find_online_riders_near(lat, lng, 100, now=now)
    assert [r.rider_id for r in found] == [just_in_time]


async def test_new_ping_brings_rider_back(client):  # I4.6
    lat, lng = lonely_spot()
    rider_id = uuid.uuid4()
    await record_ping(rider_id, lat, lng, now=time.time() - settings.rider_offline_seconds - 1)
    assert await find_online_riders_near(lat, lng, 100) == []

    await record_ping(rider_id, lat, lng)
    assert [r.rider_id for r in await find_online_riders_near(lat, lng, 100)] == [rider_id]


async def test_cleanup_of_offline_riders(client):  # I4.7
    lat, lng = lonely_spot()
    now = time.time()
    stale, fresh = uuid.uuid4(), uuid.uuid4()
    await record_ping(stale, lat, lng, now=now - settings.rider_offline_seconds - 1)
    await record_ping(fresh, lat, lng, now=now)

    removed = await remove_offline_riders(now=now)

    assert stale in removed and fresh not in removed
    assert await redis.zscore(LAST_SEEN_KEY, str(stale)) is None
    assert await redis.geopos(GEO_KEY, str(stale)) == [None]
    assert await redis.zscore(LAST_SEEN_KEY, str(fresh)) is not None


async def test_pings_are_broadcast(client, rider):  # I4.8
    lat, lng = lonely_spot()
    pubsub = redis.pubsub()
    await pubsub.subscribe(location_channel(uuid.UUID(rider["id"])))
    try:
        await pubsub.get_message(timeout=1)  # the subscribe confirmation
        await ping(client, rider, {"lat": lat, "lng": lng})

        message = None
        for _ in range(20):
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if message:
                break
        assert message is not None
        data = json.loads(message["data"])
        assert (data["rider_id"], data["lat"], data["lng"]) == (rider["id"], lat, lng)
        assert "at" in data
    finally:
        await pubsub.aclose()


async def test_latest_position_wins(client, rider):  # I4.9
    a, b = lonely_spot(), lonely_spot()
    await ping(client, rider, {"lat": a[0], "lng": a[1]})
    await ping(client, rider, {"lat": b[0], "lng": b[1]})

    [(stored_lng, stored_lat)] = await redis.geopos(GEO_KEY, rider["id"])
    assert distance_meters(b[0], b[1], stored_lat, stored_lng) < 1


async def test_eval_riders_are_online_near(client, monkeypatch):  # I4.10
    monkeypatch.setattr(settings, "eval_enabled", True)
    lat, lng = lonely_spot()
    response = await client.post(
        "/api/eval/actors", json={"riders": 5, "near": {"lat": lat, "lng": lng}}
    )
    riders = response.json()["riders"]

    for r in riders:
        assert distance_meters(lat, lng, r["lat"], r["lng"]) <= settings.eval_spread_meters + 1
    found = await find_online_riders_near(lat, lng, settings.eval_spread_meters + 10)
    assert {str(r.rider_id) for r in found} == {r["id"] for r in riders}
