"""Dispatch race tests, G1 (TEST_CASES.md I8.1 to I8.5).

Every test fires many requests or worker jobs at the same moment and then
checks the two promises from the brief, straight from the database:
never two riders for one order, never more orders than a rider can carry.
"""

import asyncio
import random
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.models import Rider
from app.db import SessionLocal
from app.dispatch.models import Offer, OfferStatus
from app.dispatch.service import expire_offer
from app.orders.models import Order
from tests.helpers import lonely_spot, menu_order, order_headers, payment_event, send_webhook
from tests.test_dispatch_api import (
    answer,
    dispatch,
    load_of,
    move,
    offers_for_order,
    offers_of,
    place,
    ready_order,
)


@pytest.fixture
def scene(make_actors):
    """Eval actors around a random spot: one restaurant, one customer, N riders."""

    async def _make(riders: int, capacity: int = 2) -> dict:
        lat, lng = lonely_spot()
        return await make_actors(
            riders=riders, restaurants=1, customers=1,
            near={"lat": lat, "lng": lng}, rider_capacity=capacity,
        )

    return _make


async def order_row(order_id: str) -> Order:
    async with SessionLocal() as session:
        return await session.get(Order, uuid.UUID(order_id))


async def check_invariants(actors: dict, order_ids: list[str]) -> None:
    """Every assigned order has exactly one accepted offer, from its own rider,
    and every rider's load equals the orders they hold and fits their capacity."""
    rider_ids = [uuid.UUID(r["id"]) for r in actors["riders"]]
    ids = [uuid.UUID(o) for o in order_ids]
    async with SessionLocal() as session:
        orders = list(await session.scalars(select(Order).where(Order.id.in_(ids))))
        accepted = list(await session.scalars(
            select(Offer).where(Offer.order_id.in_(ids), Offer.status == OfferStatus.ACCEPTED)
        ))
        riders = list(await session.scalars(select(Rider).where(Rider.id.in_(rider_ids))))

    for order in orders:
        mine = [o for o in accepted if o.order_id == order.id]
        if order.rider_id is None:
            assert mine == [], f"order {order.id} has an accepted offer but no rider"
        else:
            assert [o.rider_id for o in mine] == [order.rider_id], f"order {order.id}: {mine}"

    for rider in riders:
        holding = sum(1 for o in orders if o.rider_id == rider.id)
        assert rider.active_load == holding
        assert rider.active_load <= rider.capacity


async def accept_everything(client, actors: dict) -> list[int]:
    """Every rider accepts every offer they currently see, all at the same time."""
    calls = []
    for rider in actors["riders"]:
        for offer in await offers_of(client, rider):
            calls.append(answer(client, rider, offer["offer_id"]))
    return [r.status_code for r in await asyncio.gather(*calls)]


async def answer_after(delay: float, client, rider: dict, offer_id):
    await asyncio.sleep(delay)
    return await answer(client, rider, offer_id)


async def expire_after(delay: float, offer_id) -> None:
    """Runs the offer-expiry job after `delay` seconds, as the worker would."""
    await asyncio.sleep(delay)
    async with SessionLocal() as session:
        await expire_offer(session, offer_id)


# ---------- Tests ----------


async def test_twenty_riders_race_for_one_order(client, scene):  # I8.1
    actors = await scene(riders=20)
    await place(actors, *range(100, 2100, 100))
    riders = actors["riders"]
    order_id = await ready_order(client, actors)

    await asyncio.gather(*[dispatch(order_id) for _ in range(20)])
    offers = await offers_for_order(order_id)
    assert len(offers) == 1
    offer = offers[0]

    # All 20 riders try to accept that offer while 20 more dispatches run.
    results = await asyncio.gather(
        *[answer(client, rider, offer.id) for rider in riders],
        *[dispatch(order_id) for _ in range(20)],
    )
    codes = [r.status_code for r in results[:20]]
    assert sorted(codes) == [200] + [404] * 19

    winner = riders[codes.index(200)]
    assert str(offer.rider_id) == winner["id"]
    assert str((await order_row(order_id)).rider_id) == winner["id"]
    assert len(await offers_for_order(order_id)) == 1
    assert sum([await load_of(r) for r in riders]) == 1
    await check_invariants(actors, [order_id])


async def test_more_orders_than_riders_can_carry(client, scene):  # I8.2
    actors = await scene(riders=10, capacity=2)
    await place(actors, *range(100, 1100, 100))
    order_ids = [await ready_order(client, actors) for _ in range(30)]

    # Parallel dispatch workers (two per order) race the riders accepting.
    for _ in range(10):
        await asyncio.gather(
            *[dispatch(o) for o in order_ids for _ in range(2)],
            accept_everything(client, actors),
        )
        await check_invariants(actors, order_ids)
        assigned = [o for o in order_ids if (await order_row(o)).rider_id]
        if len(assigned) == 20:
            break

    assert len(assigned) == 20
    assert all([await load_of(r) == 2 for r in actors["riders"]])
    # Nobody is free, so the 10 leftover orders wait without offers.
    await asyncio.gather(*[dispatch(o) for o in order_ids])
    async with SessionLocal() as session:
        pending = await session.scalar(
            select(func.count()).where(
                Offer.order_id.in_([uuid.UUID(o) for o in order_ids]),
                Offer.status == OfferStatus.PENDING,
            )
        )
    assert pending == 0


async def test_accept_racing_the_expiry(client, scene):  # I8.3
    outcomes = set()
    for _ in range(8):
        actors = await scene(riders=2)
        await place(actors, 100, 200)
        first = actors["riders"][0]
        order_id = await ready_order(client, actors)
        offer = await dispatch(order_id)

        # The offer runs out in 50 ms and the expiry job fires just after, as
        # the worker would; the accept is sent anywhere from 0 to 60 ms.
        async with SessionLocal() as session:
            await session.execute(
                update(Offer)
                .where(Offer.id == offer.id)
                .values(expires_at=func.now() + timedelta(milliseconds=50))
            )
            await session.commit()

        accepted, _ = await asyncio.gather(
            answer_after(random.uniform(0, 0.06), client, first, offer.id),
            expire_after(random.uniform(0.055, 0.065), offer.id),
        )
        offers = await offers_for_order(order_id)
        order = await order_row(order_id)

        if accepted.status_code == 200:
            outcomes.add("accepted")
            assert str(order.rider_id) == first["id"]
            assert [o.status for o in offers] == ["ACCEPTED"]
        else:
            outcomes.add("expired")
            assert accepted.json()["error"]["code"] == "OFFER_EXPIRED"
            assert order.rider_id is None
            assert offers[0].status == "EXPIRED"
            # The expiry job already offered it to the next rider.
            assert [o.status for o in offers[1:]] in ([], ["PENDING"])
            assert await load_of(first) == 0
        await check_invariants(actors, [order_id])
    assert outcomes  # at least one round ran (which side wins is up to timing)


async def test_webhook_replayed_after_order_moved_on(client, scene):  # I8.4
    actors = await scene(riders=1)
    customer, restaurant = actors["customers"][0], actors["restaurants"][0]
    created = await client.post(
        "/api/orders", json=menu_order(restaurant, 1), headers=order_headers(customer["token"])
    )
    order = created.json()
    event = payment_event(order["id"], order["total"])
    assert (await send_webhook(client, event)).json()["result"] == "PAID"
    for status in ("ACCEPTED", "READY"):
        assert (await move(client, order["id"], restaurant["token"], status)).status_code == 200

    # The provider re-sends the same event (10 times at once), and a new event
    # for the same payment, long after the order moved on.
    replays = await asyncio.gather(*[send_webhook(client, event) for _ in range(10)])
    assert {(r.status_code, r.json()["duplicate"], r.json()["result"]) for r in replays} == {
        (200, True, "PAID")
    }
    fresh = await send_webhook(client, payment_event(order["id"], order["total"]))
    assert fresh.json() == {"received": True, "duplicate": False, "result": "ALREADY_PAID"}

    row = await order_row(order["id"])
    assert (row.status, row.payment_status) == ("READY", "PAID")


async def test_cancel_racing_accept(client, scene, admin_token):  # I8.5
    for _ in range(5):
        actors = await scene(riders=1)
        await place(actors, 100)
        rider = actors["riders"][0]
        order_id = await ready_order(client, actors)
        offer = await dispatch(order_id)

        accepted, cancelled = await asyncio.gather(
            answer(client, rider, offer.id), move(client, order_id, admin_token, "CANCELLED")
        )

        assert cancelled.status_code == 200
        assert (await order_row(order_id)).status == "CANCELLED"
        assert await load_of(rider) == 0  # freed again, whichever side won
        assert accepted.status_code in (200, 409)
        if accepted.status_code == 409:
            assert accepted.json()["error"]["code"] in ("OFFER_NOT_PENDING", "ORDER_UNAVAILABLE")
        assert all(o.status != "PENDING" for o in await offers_for_order(order_id))
