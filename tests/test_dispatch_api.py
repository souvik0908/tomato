"""Integration tests for dispatch (TEST_CASES.md I5.1 to I5.19).

Dispatch jobs are run by calling the job functions directly, exactly as the
worker would, so each test controls when they run. I5.17 runs a real worker.
"""

import asyncio
import time
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.models import Rider
from app.config import settings
from app.db import SessionLocal
from app.dispatch.models import Offer, OfferStatus
from app.dispatch.service import dispatch_order, expire_offer, redispatch_waiting_orders
from app.redis_client import redis
from app.riders.service import record_ping
from app.worker import build_worker, stop_worker
from tests.helpers import auth, lonely_spot, menu_order, north_of, order_headers, pay

# ---------- Helpers ----------


@pytest.fixture
def scene(client, make_actors):
    """Eval actors around a random spot: one restaurant, one customer, N riders."""

    async def _make(riders: int = 3, capacity: int = 2) -> dict:
        lat, lng = lonely_spot()
        return await make_actors(
            riders=riders, restaurants=1, customers=1,
            near={"lat": lat, "lng": lng}, rider_capacity=capacity,
        )

    return _make


async def place(actors: dict, *meters: float) -> None:
    """Puts rider i exactly meters[i] north of the restaurant (and online)."""
    restaurant = actors["restaurants"][0]
    for rider, distance in zip(actors["riders"], meters, strict=True):
        spot = north_of(restaurant["lat"], restaurant["lng"], distance)
        await record_ping(uuid.UUID(rider["id"]), *spot)


async def move(client, order_id: str, token: str, status: str):
    return await client.post(
        f"/api/orders/{order_id}/status", json={"status": status}, headers=auth(token)
    )


async def ready_order(client, actors: dict) -> str:
    """An order that is placed, paid, accepted and READY. Returns its id."""
    customer, restaurant = actors["customers"][0], actors["restaurants"][0]
    created = await client.post(
        "/api/orders", json=menu_order(restaurant, 1), headers=order_headers(customer["token"])
    )
    order = created.json()
    await pay(client, order)
    for status in ("ACCEPTED", "READY"):
        assert (await move(client, order["id"], restaurant["token"], status)).status_code == 200
    return order["id"]


async def dispatch(order_id: str) -> Offer | None:
    async with SessionLocal() as session:
        return await dispatch_order(session, uuid.UUID(order_id))


async def offers_of(client, rider: dict) -> list[dict]:
    response = await client.get(f"/api/riders/{rider['id']}/offers", headers=auth(rider["token"]))
    assert response.status_code == 200
    return response.json()["offers"]


async def answer(client, rider: dict, offer_id, action: str = "accept"):
    return await client.post(
        f"/api/riders/{rider['id']}/offers/{offer_id}/{action}", headers=auth(rider["token"])
    )


async def load_of(rider: dict) -> int:
    async with SessionLocal() as session:
        return await session.scalar(
            select(Rider.active_load).where(Rider.id == uuid.UUID(rider["id"]))
        )


async def offers_for_order(order_id: str) -> list[Offer]:
    async with SessionLocal() as session:
        result = await session.scalars(
            select(Offer).where(Offer.order_id == uuid.UUID(order_id)).order_by(Offer.created_at)
        )
        return list(result)


async def make_overdue(offer_id) -> None:
    async with SessionLocal() as session:
        await session.execute(
            update(Offer)
            .where(Offer.id == offer_id)
            .values(expires_at=func.now() - timedelta(seconds=1))
        )
        await session.commit()


async def job_queued(job_id: str) -> bool:
    return bool(await redis.exists(f"arq:job:{job_id}"))


def rider_id(rider: dict) -> uuid.UUID:
    return uuid.UUID(rider["id"])


# ---------- Tests ----------


async def test_ready_queues_a_dispatch(client, scene):  # I5.1
    actors = await scene(riders=1)
    await place(actors, 200)
    order_id = await ready_order(client, actors)

    assert await job_queued(f"dispatch:{order_id}")
    assert await offers_for_order(order_id) == []


async def test_nearest_free_rider_gets_the_offer(client, scene):  # I5.2
    actors = await scene(riders=3)
    await place(actors, 1000, 300, 2500)
    near, mid, far = actors["riders"][1], actors["riders"][0], actors["riders"][2]
    order_id = await ready_order(client, actors)

    offer = await dispatch(order_id)

    assert offer.rider_id == rider_id(near)
    listed = await offers_of(client, near)
    assert [(o["offer_id"], o["order_id"]) for o in listed] == [(str(offer.id), order_id)]
    # Both times come from the database clock (which may differ slightly from ours).
    assert datetime.fromisoformat(listed[0]["expires_at"]) == offer.expires_at
    assert offer.expires_at - offer.created_at == timedelta(seconds=settings.offer_timeout_seconds)
    assert await offers_of(client, mid) == [] and await offers_of(client, far) == []
    assert await job_queued(f"expire:{offer.id}")


async def test_widening_radius(client, scene, monkeypatch):  # I5.3
    monkeypatch.setattr(settings, "surge_enabled", False)  # surge would reach the 9 km rider
    actors = await scene(riders=1)
    await place(actors, 4000)
    offer = await dispatch(await ready_order(client, actors))
    assert offer.rider_id == rider_id(actors["riders"][0])

    too_far = await scene(riders=1)
    await place(too_far, 9000)
    assert await dispatch(await ready_order(client, too_far)) is None


async def test_offline_riders_are_skipped(client, scene):  # I5.4
    actors = await scene(riders=2)
    await place(actors, 200, 800)
    restaurant = actors["restaurants"][0]
    silent = actors["riders"][0]
    await record_ping(
        rider_id(silent), *north_of(restaurant["lat"], restaurant["lng"], 200),
        now=time.time() - settings.rider_offline_seconds - 1,
    )

    offer = await dispatch(await ready_order(client, actors))
    assert offer.rider_id == rider_id(actors["riders"][1])


async def test_busy_riders_are_skipped(client, scene):  # I5.5
    # A pending offer counts toward capacity.
    actors = await scene(riders=2, capacity=1)
    await place(actors, 200, 800)
    first = await dispatch(await ready_order(client, actors))
    second = await dispatch(await ready_order(client, actors))
    assert first.rider_id == rider_id(actors["riders"][0])
    assert second.rider_id == rider_id(actors["riders"][1])

    # A rider already carrying their capacity is skipped.
    full = await scene(riders=2, capacity=1)
    await place(full, 200, 800)
    async with SessionLocal() as session:
        await session.execute(
            update(Rider).where(Rider.id == rider_id(full["riders"][0])).values(active_load=1)
        )
        await session.commit()
    offer = await dispatch(await ready_order(client, full))
    assert offer.rider_id == rider_id(full["riders"][1])


async def test_accept_and_deliver(client, scene):  # I5.6
    actors = await scene(riders=1)
    await place(actors, 300)
    rider, customer = actors["riders"][0], actors["customers"][0]
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)

    accepted = await answer(client, rider, offer.id)
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"
    order = (await client.get(f"/api/orders/{order_id}", headers=auth(customer["token"]))).json()
    assert order["rider_id"] == rider["id"]
    assert await load_of(rider) == 1
    assert await offers_of(client, rider) == []

    for status in ("PICKED_UP", "DELIVERED"):
        assert (await move(client, order_id, rider["token"], status)).status_code == 200
    assert await load_of(rider) == 0


async def test_offer_expires(client, scene):  # I5.7
    actors = await scene(riders=2)
    await place(actors, 200, 800)
    first_rider, next_rider = actors["riders"]
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)
    await make_overdue(offer.id)

    late = await answer(client, first_rider, offer.id)
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "OFFER_EXPIRED"

    async with SessionLocal() as session:
        await expire_offer(session, offer.id)
    offers = await offers_for_order(order_id)
    assert [(o.rider_id, o.status) for o in offers] == [
        (rider_id(first_rider), "EXPIRED"), (rider_id(next_rider), "PENDING")
    ]


async def test_reject_moves_to_next_rider(client, scene):  # I5.8
    actors = await scene(riders=2)
    await place(actors, 200, 800)
    nearest, other = actors["riders"]
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)

    rejected = await answer(client, nearest, offer.id, "reject")
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert await job_queued(f"dispatch:{order_id}")

    again = await dispatch(order_id)
    assert again.rider_id == rider_id(other)


async def test_new_round_after_everyone_tried(client, scene):  # I5.9
    actors = await scene(riders=1)
    await place(actors, 300)
    rider = actors["riders"][0]
    order_id = await ready_order(client, actors)
    first = await dispatch(order_id)
    await answer(client, rider, first.id, "reject")

    second = await dispatch(order_id)
    assert second.rider_id == rider_id(rider)
    assert (first.round, second.round) == (1, 2)


async def test_nobody_free_then_a_rider_appears(client, scene, monkeypatch):  # I5.10
    monkeypatch.setattr(settings, "surge_enabled", False)  # surge would reach the 9 km rider
    actors = await scene(riders=1)
    await place(actors, 9000)
    order_id = await ready_order(client, actors)
    assert await dispatch(order_id) is None

    await place(actors, 500)
    async with SessionLocal() as session:
        queued = await redispatch_waiting_orders(session)
    assert uuid.UUID(order_id) in queued

    offer = await dispatch(order_id)
    assert offer.rider_id == rider_id(actors["riders"][0])


async def test_who_can_see_and_act(client, scene, admin_token):  # I5.11
    actors = await scene(riders=2)
    await place(actors, 200, 800)
    a, b = actors["riders"]
    offer = await dispatch(await ready_order(client, actors))

    via_a_path = await client.post(
        f"/api/riders/{a['id']}/offers/{offer.id}/accept", headers=auth(b["token"])
    )
    assert via_a_path.status_code == 403
    via_own_path = await answer(client, b, offer.id)
    assert via_own_path.status_code == 404
    assert via_own_path.json()["error"]["code"] == "OFFER_NOT_FOUND"

    for token, expected in ((actors["customers"][0]["token"], 403), (admin_token, 200),
                            (b["token"], 403)):
        response = await client.get(f"/api/riders/{a['id']}/offers", headers=auth(token))
        assert response.status_code == expected
    admin_view = await client.get(f"/api/riders/{a['id']}/offers", headers=auth(admin_token))
    assert [o["offer_id"] for o in admin_view.json()["offers"]] == [str(offer.id)]


async def test_answering_twice(client, scene):  # I5.12
    actors = await scene(riders=1)
    await place(actors, 300)
    rider = actors["riders"][0]
    offer = await dispatch(await ready_order(client, actors))
    await answer(client, rider, offer.id)

    for action in ("accept", "reject"):
        response = await answer(client, rider, offer.id, action)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "OFFER_NOT_PENDING"


async def test_parallel_dispatch_of_one_order(client, scene):  # I5.13
    actors = await scene(riders=3)
    await place(actors, 200, 400, 600)
    order_id = await ready_order(client, actors)

    await asyncio.gather(*[dispatch(order_id) for _ in range(10)])

    pending = [o for o in await offers_for_order(order_id) if o.status == "PENDING"]
    assert len(pending) == 1


async def test_parallel_accepts_of_one_offer(client, scene):  # I5.14
    actors = await scene(riders=1)
    await place(actors, 300)
    rider = actors["riders"][0]
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)

    results = await asyncio.gather(*[answer(client, rider, offer.id) for _ in range(10)])

    assert sorted(r.status_code for r in results) == [200] + [409] * 9
    assert await load_of(rider) == 1


async def test_capacity_under_parallel_accepts(client, scene):  # I5.15
    actors = await scene(riders=1, capacity=2)
    await place(actors, 300)
    rider = actors["riders"][0]
    order_ids = [await ready_order(client, actors) for _ in range(5)]

    # Force 5 pending offers on one rider (dispatch itself would stop at 2).
    offer_ids = [uuid.uuid4() for _ in order_ids]
    async with SessionLocal() as session:
        expires = await session.scalar(select(func.now())) + timedelta(seconds=60)
        session.add_all([
            Offer(id=offer_id, order_id=uuid.UUID(order_id), rider_id=rider_id(rider),
                  status=OfferStatus.PENDING, round=1, distance_meters=300, expires_at=expires)
            for offer_id, order_id in zip(offer_ids, order_ids, strict=True)
        ])
        await session.commit()

    results = await asyncio.gather(*[answer(client, rider, o) for o in offer_ids])

    codes = sorted(r.status_code for r in results)
    assert codes == [200, 200, 409, 409, 409]
    assert {r.json()["error"]["code"] for r in results if r.status_code == 409} == {
        "RIDER_AT_CAPACITY"
    }
    assert await load_of(rider) == 2
    async with SessionLocal() as session:
        statuses = await session.scalars(select(Offer.status).where(Offer.id.in_(offer_ids)))
        assert sorted(statuses) == ["ACCEPTED", "ACCEPTED", "CANCELLED", "CANCELLED", "CANCELLED"]


async def test_cancelling(client, scene, admin_token):  # I5.16
    actors = await scene(riders=1)
    await place(actors, 300)
    rider = actors["riders"][0]

    # (a) A pending offer is withdrawn.
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)
    assert (await move(client, order_id, admin_token, "CANCELLED")).status_code == 200
    assert (await offers_for_order(order_id))[0].status == "CANCELLED"
    assert await offers_of(client, rider) == []
    late = await answer(client, rider, offer.id)
    assert late.json()["error"]["code"] == "OFFER_NOT_PENDING"

    # (b) The rider's slot is freed.
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)
    await answer(client, rider, offer.id)
    assert await load_of(rider) == 1
    await move(client, order_id, admin_token, "CANCELLED")
    assert await load_of(rider) == 0


async def test_real_worker_end_to_end(client, scene):  # I5.17
    actors = await scene(riders=1)
    await place(actors, 300)
    rider = actors["riders"][0]

    worker = build_worker()
    task = asyncio.create_task(worker.async_run())
    try:
        order_id = await ready_order(client, actors)
        offers = []
        for _ in range(40):
            offers = await offers_of(client, rider)
            if offers:
                break
            await asyncio.sleep(0.25)
        assert [o["order_id"] for o in offers] == [order_id]
    finally:
        await stop_worker(worker)
        task.cancel()


async def test_lost_expiry_job_is_recovered(client, scene):  # I5.18
    actors = await scene(riders=1)
    await place(actors, 300)
    order_id = await ready_order(client, actors)
    offer = await dispatch(order_id)
    await make_overdue(offer.id)

    async with SessionLocal() as session:
        queued = await redispatch_waiting_orders(session)

    assert (await offers_for_order(order_id))[0].status == "EXPIRED"
    assert uuid.UUID(order_id) in queued


async def test_unknown_ids_in_redis_are_skipped(client, scene):  # I5.19
    actors = await scene(riders=1)
    await place(actors, 500)
    restaurant = actors["restaurants"][0]
    await record_ping(uuid.uuid4(), *north_of(restaurant["lat"], restaurant["lng"], 100))

    offer = await dispatch(await ready_order(client, actors))
    assert offer.rider_id == rider_id(actors["riders"][0])
