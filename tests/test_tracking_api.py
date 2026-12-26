"""Integration tests for live tracking (TEST_CASES.md I6.1 to I6.14).

An event stream never ends on its own, and the in-process test client waits
for the whole response, so live streams are read from a real uvicorn server
started inside the test process (same app, same test databases).
"""

import asyncio
import json
import socket
import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn

from app.config import settings
from app.main import app
from app.redis_client import redis
from app.tracking.eta import eta_seconds
from app.tracking.events import order_channel, publish_order_update
from tests.helpers import auth, lonely_spot, north_of, order_headers, pay
from tests.test_dispatch_api import answer, dispatch, move

# ---------- Live server and stream reader ----------


@pytest.fixture
async def live():
    """A real HTTP server for the app on a free local port. Yields its base URL."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(app, lifespan="off", log_level="warning", timeout_graceful_shutdown=2)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    await task


class Events:
    """Reads one Server-Sent Event at a time from a streaming response."""

    def __init__(self, response: httpx.Response):
        self._lines = response.aiter_lines()

    async def next(self, timeout: float = 5) -> tuple[str, dict | None] | None:
        """(event, data), ("heartbeat", None), or None once the stream has closed."""
        return await asyncio.wait_for(self._read(), timeout)

    async def _read(self):
        event = data = None
        comment = False
        async for line in self._lines:
            if line == "":
                if event:
                    return event, json.loads(data)
                if comment:
                    return "heartbeat", None
            elif line.startswith(":"):
                comment = True
            elif line.startswith("event: "):
                event = line[len("event: "):]
            elif line.startswith("data: "):
                data = line[len("data: "):]
        return None


@asynccontextmanager
async def track(live: str, order_id: str, token: str, in_query: bool = False):
    """Opens the tracking stream and yields an Events reader."""
    params = {"token": token} if in_query else None
    headers = None if in_query else auth(token)
    async with (
        httpx.AsyncClient(base_url=live, timeout=10) as http,
        http.stream("GET", f"/api/orders/{order_id}/track", params=params, headers=headers) as r,
    ):
        assert r.status_code == 200, await r.aread()
        assert r.headers["content-type"].startswith("text/event-stream")
        yield Events(r)


# ---------- Scene helpers ----------


@pytest.fixture
def scene(make_actors):
    """Around a random spot: one restaurant, one customer, two riders (capacity 2).
    Rider 0 waits 500 m south of the restaurant; rider 1 is offline until placed."""

    async def _make() -> dict:
        lat, lng = lonely_spot()
        actors = await make_actors(
            riders=2, restaurants=1, customers=1, near={"lat": lat, "lng": lng}
        )
        restaurant = actors["restaurants"][0]
        actors["pickup"] = (restaurant["lat"], restaurant["lng"])
        actors["drop"] = north_of(*actors["pickup"], 2000)
        # Rider 1 starts far away so dispatch always picks rider 0.
        await ping(actors["riders"][1], *north_of(*actors["pickup"], -50_000))
        await ping(actors["riders"][0], *north_of(*actors["pickup"], -500))
        return actors

    return _make


async def ping(rider: dict, lat: float, lng: float) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        response = await c.post(
            f"/api/riders/{rider['id']}/location", json={"lat": lat, "lng": lng},
            headers=auth(rider["token"]),
        )
    assert response.status_code == 200, response.text


async def place_order(client, actors: dict) -> str:
    """A paid PLACED order delivered 2 km north of the restaurant. Returns its id."""
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    lat, lng = actors["drop"]
    body = {
        "restaurant_id": restaurant["id"],
        "items": [{"menu_item_id": restaurant["menu"][0]["id"], "quantity": 1}],
        "delivery": {"lat": lat, "lng": lng, "address": "Tracking Street"},
    }
    response = await client.post("/api/orders", json=body, headers=order_headers(customer["token"]))
    assert response.status_code == 201, response.text
    await pay(client, response.json())
    return response.json()["id"]


async def assign(client, actors: dict, order_id: str) -> None:
    """Takes a PLACED order to READY and has rider 0 accept it."""
    restaurant, rider = actors["restaurants"][0], actors["riders"][0]
    for status in ("ACCEPTED", "READY"):
        assert (await move(client, order_id, restaurant["token"], status)).status_code == 200
    offer = await dispatch(order_id)
    assert offer.rider_id == uuid.UUID(rider["id"])
    assert (await answer(client, rider, offer.id)).status_code == 200


def expected_eta(actors: dict, status: str, rider_at: tuple[float, float]) -> int:
    return eta_seconds(status, rider_at, actors["pickup"], actors["drop"])


async def next_real(events: Events) -> tuple[str, dict | None] | None:
    """The next event that isn't a heartbeat."""
    while True:
        item = await events.next()
        if item is None or item[0] != "heartbeat":
            return item


# ---------- Access ----------


async def test_token_is_required(client, scene):  # I6.1
    order_id = await place_order(client, await scene())

    response = await client.get(f"/api/orders/{order_id}/track")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"

    bad = await client.get(f"/api/orders/{order_id}/track", params={"token": "nonsense"})
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "TOKEN_INVALID"


async def test_token_in_query_works(client, scene, live):  # I6.2
    actors = await scene()
    order_id = await place_order(client, actors)

    async with track(live, order_id, actors["customers"][0]["token"], in_query=True) as events:
        event, data = await events.next()

    assert event == "snapshot"
    assert data["order_id"] == order_id


async def test_only_people_connected_to_the_order(client, scene, live, admin_token):  # I6.3
    actors, other = await scene(), await scene()
    order_id = await place_order(client, actors)

    stranger = await client.get(
        f"/api/orders/{order_id}/track", headers=auth(other["customers"][0]["token"])
    )
    assert stranger.status_code == 404
    assert stranger.json()["error"]["code"] == "ORDER_NOT_FOUND"

    unassigned_rider = await client.get(
        f"/api/orders/{order_id}/track", headers=auth(actors["riders"][0]["token"])
    )
    assert unassigned_rider.status_code == 404

    for token in (actors["restaurants"][0]["token"], admin_token):
        async with track(live, order_id, token) as events:
            assert (await events.next())[0] == "snapshot"


# ---------- Snapshot ----------


async def test_snapshot_before_a_rider(client, scene, live):  # I6.4
    actors = await scene()
    order_id = await place_order(client, actors)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        event, data = await events.next()

    assert event == "snapshot"
    assert data == {
        "order_id": order_id, "status": "PLACED", "rider_id": None,
        "rider_location": None, "eta_seconds": None,
    }


async def test_snapshot_with_a_rider(client, scene, live):  # I6.5
    actors = await scene()
    order_id = await place_order(client, actors)
    await assign(client, actors, order_id)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        event, data = await events.next()

    rider_at = north_of(*actors["pickup"], -500)
    assert event == "snapshot"
    assert data["status"] == "READY"
    assert data["rider_id"] == actors["riders"][0]["id"]
    # Redis stores positions with sub-meter rounding.
    assert data["rider_location"]["lat"] == pytest.approx(rider_at[0], abs=1e-5)
    assert data["rider_location"]["lng"] == pytest.approx(rider_at[1], abs=1e-5)
    assert abs(data["eta_seconds"] - expected_eta(actors, "READY", rider_at)) <= 1


async def test_finished_order_gives_snapshot_and_closes(client, scene):  # I6.6
    actors = await scene()
    order_id = await place_order(client, actors)
    customer = actors["customers"][0]
    assert (await move(client, order_id, customer["token"], "CANCELLED")).status_code == 200

    # The in-process client reads the whole response, so this only returns if it closed.
    response = await client.get(f"/api/orders/{order_id}/track", headers=auth(customer["token"]))

    assert response.status_code == 200
    assert response.text.count("event: ") == 1
    assert response.text.startswith("event: snapshot")
    assert '"status": "CANCELLED"' in response.text


# ---------- Live updates ----------


async def test_status_changes_are_pushed(client, scene, live):  # I6.7
    actors = await scene()
    order_id = await place_order(client, actors)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        await move(client, order_id, actors["restaurants"][0]["token"], "ACCEPTED")
        event, data = await next_real(events)

    assert event == "status"
    assert data == {"order_id": order_id, "status": "ACCEPTED", "rider_id": None,
                    "eta_seconds": None}


async def test_rider_assignment_then_locations_with_eta(client, scene, live):  # I6.8
    actors = await scene()
    rider = actors["riders"][0]
    order_id = await place_order(client, actors)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        await assign(client, actors, order_id)
        statuses = [await next_real(events) for _ in range(3)]  # ACCEPTED, READY, rider assigned

        assert [(e, d["status"], d["rider_id"]) for e, d in statuses] == [
            ("status", "ACCEPTED", None),
            ("status", "READY", None),
            ("status", "READY", rider["id"]),
        ]
        assert statuses[2][1]["eta_seconds"] is not None  # from the rider's last ping

        etas = []
        for meters in (-300, -100):  # riding toward the restaurant
            spot = north_of(*actors["pickup"], meters)
            await ping(rider, *spot)
            event, data = await next_real(events)
            assert event == "location"
            assert (data["lat"], data["lng"]) == spot
            assert data["rider_id"] == rider["id"]
            assert data["eta_seconds"] == expected_eta(actors, "READY", spot)
            etas.append(data["eta_seconds"])

    assert etas[0] > etas[1] > 0


async def test_eta_after_pickup(client, scene, live):  # I6.9
    actors = await scene()
    rider = actors["riders"][0]
    order_id = await place_order(client, actors)
    await assign(client, actors, order_id)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        await ping(rider, *actors["pickup"])
        await next_real(events)  # location at the restaurant
        await move(client, order_id, rider["token"], "PICKED_UP")
        event, data = await next_real(events)
        assert (event, data["status"]) == ("status", "PICKED_UP")
        assert data["eta_seconds"] == expected_eta(actors, "PICKED_UP", actors["pickup"])

        halfway = north_of(*actors["pickup"], 1000)
        await ping(rider, *halfway)
        event, data = await next_real(events)

    assert event == "location"
    assert data["eta_seconds"] == expected_eta(actors, "PICKED_UP", halfway)
    assert 0 < data["eta_seconds"] < expected_eta(actors, "PICKED_UP", actors["pickup"])


async def test_delivery_ends_the_stream(client, scene, live):  # I6.10
    actors = await scene()
    rider = actors["riders"][0]
    order_id = await place_order(client, actors)
    await assign(client, actors, order_id)
    await move(client, order_id, rider["token"], "PICKED_UP")

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        await move(client, order_id, rider["token"], "DELIVERED")
        event, data = await next_real(events)
        assert (event, data["status"], data["eta_seconds"]) == ("status", "DELIVERED", None)
        assert await events.next() is None  # closed by the server


async def test_heartbeat_when_idle(client, scene, live, monkeypatch):  # I6.11
    monkeypatch.setattr(settings, "track_heartbeat_seconds", 1)
    actors = await scene()
    order_id = await place_order(client, actors)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        started = asyncio.get_running_loop().time()
        assert await events.next(timeout=3) == ("heartbeat", None)
        # Sent because the stream was idle, not straight away.
        assert asyncio.get_running_loop().time() - started >= 0.8


async def test_other_riders_pings_are_not_sent(client, scene, live):  # I6.12
    actors = await scene()
    mine, other = actors["riders"]
    order_id = await place_order(client, actors)
    await assign(client, actors, order_id)

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot
        await ping(other, *north_of(*actors["pickup"], -40_000))
        await ping(mine, *actors["pickup"])
        event, data = await next_real(events)

    assert event == "location"
    assert data["rider_id"] == mine["id"]


async def test_old_updates_are_skipped(client, scene, live):  # I6.13
    actors = await scene()
    order_id = await place_order(client, actors)
    await move(client, order_id, actors["restaurants"][0]["token"], "ACCEPTED")

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()  # snapshot: ACCEPTED
        # A late copy of an earlier update must not move the order backwards.
        await publish_order_update(uuid.UUID(order_id), "PLACED", None)
        await publish_order_update(uuid.UUID(order_id), "ACCEPTED", None)
        await move(client, order_id, actors["restaurants"][0]["token"], "READY")
        event, data = await next_real(events)

    assert (event, data["status"]) == ("status", "READY")


async def test_disconnect_releases_the_subscription(client, scene, live):  # I6.14
    actors = await scene()
    order_id = await place_order(client, actors)
    channel = order_channel(uuid.UUID(order_id))

    async with track(live, order_id, actors["customers"][0]["token"]) as events:
        await events.next()
        assert (await redis.pubsub_numsub(channel))[0][1] == 1

    for _ in range(50):  # the server notices the disconnect shortly after
        if (await redis.pubsub_numsub(channel))[0][1] == 0:
            break
        await asyncio.sleep(0.1)
    assert (await redis.pubsub_numsub(channel))[0][1] == 0
