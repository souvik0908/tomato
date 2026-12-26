"""Integration tests for order endpoints (TEST_CASES.md I2.1 to I2.14)."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.orders.models import Order, OrderEvent
from tests.helpers import DELIVERY, assign_rider, auth, menu_order, order_headers, pay


async def count_orders(customer_id: str) -> int:
    async with SessionLocal() as session:
        return await session.scalar(
            select(func.count()).where(Order.customer_id == uuid.UUID(customer_id))
        )


async def events_of(order_id: str) -> list[tuple]:
    async with SessionLocal() as session:
        rows = await session.execute(
            select(OrderEvent.from_status, OrderEvent.to_status, OrderEvent.actor_role)
            .where(OrderEvent.order_id == uuid.UUID(order_id))
            .order_by(OrderEvent.created_at)
        )
        return [tuple(row) for row in rows]


@pytest.fixture
async def world(make_actors):
    """One customer, one restaurant (with its seeded menu) and one rider."""
    actors = await make_actors(riders=1, restaurants=1, customers=1)
    return {
        "customer": actors["customers"][0],
        "restaurant": actors["restaurants"][0],
        "rider": actors["riders"][0],
    }


@pytest.fixture
def place(client, world):
    """Places (and by default pays for) an order as the world's customer; returns its JSON."""

    async def _place(body: dict | None = None, paid: bool = True) -> dict:
        body = body or menu_order(world["restaurant"], 1)
        response = await client.post(
            "/api/orders", json=body, headers=order_headers(world["customer"]["token"])
        )
        assert response.status_code == 201, response.text
        if paid:
            await pay(client, response.json())
        return response.json()

    return _place


async def move(client, order_id: str, token: str, status: str, reason: str | None = None):
    body = {"status": status} | ({"reason": reason} if reason else {})
    return await client.post(f"/api/orders/{order_id}/status", json=body, headers=auth(token))


async def test_order_from_menu_items(client, world):  # I2.1
    # Seeded menu: Biryani 250, Roll 120, Lassi 60.
    body = menu_order(world["restaurant"], 2, 0, 1)
    response = await client.post(
        "/api/orders", json=body, headers=order_headers(world["customer"]["token"])
    )
    assert response.status_code == 201
    order = response.json()

    assert {"id", "status", "total"} <= order.keys()
    assert order["status"] == "PLACED"
    assert order["total"] == 560.0
    assert [(i["name"], i["unit_price"], i["quantity"]) for i in order["items"]] == [
        ("Chicken Biryani", 250.0, 2), ("Mango Lassi", 60.0, 1)
    ]
    assert await events_of(order["id"]) == [(None, "PLACED", "customer")]


async def test_free_form_and_mixed_items(place, world):  # I2.2
    body = menu_order(world["restaurant"], 1)
    body["items"].append({"name": "Extra raita", "quantity": 2, "unit_price": 30.5})
    order = await place(body)

    assert order["total"] == 311.0
    assert order["items"][1] == {
        "menu_item_id": None, "name": "Extra raita", "unit_price": 30.5,
        "quantity": 2, "line_total": 61.0,
    }


async def test_idempotent_replay(client, world):  # I2.3
    body = menu_order(world["restaurant"], 1)
    headers = order_headers(world["customer"]["token"], key="retry-me")

    first = await client.post("/api/orders", json=body, headers=headers)
    second = await client.post("/api/orders", json=body, headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert second.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first.headers
    assert await count_orders(world["customer"]["id"]) == 1


async def test_key_reused_for_different_body(client, world):  # I2.4
    headers = order_headers(world["customer"]["token"], key="same-key")
    first = await client.post("/api/orders", json=menu_order(world["restaurant"], 1),
                              headers=headers)
    other = await client.post("/api/orders", json=menu_order(world["restaurant"], 2),
                              headers=headers)

    assert other.status_code == 409
    error = other.json()["error"]
    assert error["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert error["details"]["order_id"] == first.json()["id"]


async def test_keys_are_per_customer(client, make_actors):  # I2.5
    actors = await make_actors(riders=0, customers=2)
    body = menu_order(actors["restaurants"][0], 1)
    ids = set()
    for customer in actors["customers"]:
        response = await client.post(
            "/api/orders", json=body, headers=order_headers(customer["token"], key="shared")
        )
        assert response.status_code == 201
        ids.add(response.json()["id"])
    assert len(ids) == 2


async def test_concurrent_retries_create_one_order(client, world):  # I2.6
    body = menu_order(world["restaurant"], 1)
    headers = order_headers(world["customer"]["token"], key="burst")

    responses = await asyncio.gather(
        *[client.post("/api/orders", json=body, headers=headers) for _ in range(10)]
    )
    assert {r.status_code for r in responses} == {201}
    assert len({r.json()["id"] for r in responses}) == 1
    assert await count_orders(world["customer"]["id"]) == 1


async def test_missing_idempotency_key(client, world):  # I2.7
    body = menu_order(world["restaurant"], 1)
    token = world["customer"]["token"]
    for headers in (auth(token), {**auth(token), "Idempotency-Key": "   "}):
        response = await client.post("/api/orders", json=body, headers=headers)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


async def test_only_customers_can_order(client, world):  # I2.8
    body = menu_order(world["restaurant"], 1)
    for actor in (world["restaurant"], world["rider"]):
        headers = order_headers(actor["token"])
        response = await client.post("/api/orders", json=body, headers=headers)
        assert response.status_code == 403


async def test_bad_restaurant_or_items(client, make_actors):  # I2.9
    actors = await make_actors(riders=0, restaurants=2)
    a, b = actors["restaurants"]
    customer = actors["customers"][0]

    async def post(body):
        return await client.post("/api/orders", json=body, headers=order_headers(customer["token"]))

    unknown = await post({**menu_order(a, 1), "restaurant_id": str(uuid.uuid4())})
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "RESTAURANT_NOT_FOUND"

    foreign_item = {**menu_order(b, 1), "restaurant_id": a["id"]}
    wrong = await post(foreign_item)
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "ITEM_NOT_IN_RESTAURANT"
    assert wrong.json()["error"]["details"]["not_in_restaurant"] == [b["menu"][0]["id"]]

    switched_off = await client.patch(
        f"/api/restaurants/me/menu/{a['menu'][0]['id']}",
        json={"is_available": False}, headers=auth(a["token"]),
    )
    assert switched_off.status_code == 200
    off = await post(menu_order(a, 1))
    assert off.status_code == 422
    assert off.json()["error"]["code"] == "ITEM_UNAVAILABLE"
    assert off.json()["error"]["details"]["unavailable"] == [a["menu"][0]["id"]]

    assert await count_orders(customer["id"]) == 0


async def test_who_can_view_an_order(client, make_actors, admin_token):  # I2.10
    actors = await make_actors(riders=2, restaurants=2, customers=2)
    restaurant, other_restaurant = actors["restaurants"]
    customer, other_customer = actors["customers"]
    rider, other_rider = actors["riders"]

    created = await client.post(
        "/api/orders", json=menu_order(restaurant, 1), headers=order_headers(customer["token"])
    )
    order_id = created.json()["id"]
    await assign_rider(order_id, rider["id"])

    for token in (customer["token"], restaurant["token"], admin_token, rider["token"]):
        assert (await client.get(f"/api/orders/{order_id}", headers=auth(token))).status_code == 200
    for actor in (other_customer, other_restaurant, other_rider):
        response = await client.get(f"/api/orders/{order_id}", headers=auth(actor["token"]))
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "ORDER_NOT_FOUND"


async def test_full_lifecycle(client, world, place):  # I2.11
    order_id = (await place())["id"]
    restaurant, rider = world["restaurant"]["token"], world["rider"]["token"]

    assert (await move(client, order_id, restaurant, "ACCEPTED")).json()["status"] == "ACCEPTED"
    assert (await move(client, order_id, restaurant, "READY")).json()["status"] == "READY"
    await assign_rider(order_id, world["rider"]["id"])
    assert (await move(client, order_id, rider, "PICKED_UP")).json()["status"] == "PICKED_UP"
    delivered = await move(client, order_id, rider, "DELIVERED")
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "DELIVERED"

    assert await events_of(order_id) == [
        (None, "PLACED", "customer"),
        ("PLACED", "ACCEPTED", "restaurant"),
        ("ACCEPTED", "READY", "restaurant"),
        ("READY", "PICKED_UP", "rider"),
        ("PICKED_UP", "DELIVERED", "rider"),
    ]


async def test_cancellation_rules(client, world, place, admin_token):  # I2.12
    customer, restaurant = world["customer"]["token"], world["restaurant"]["token"]

    # Customer can cancel while PLACED; the reason is stored.
    order = await place()
    cancelled = await move(client, order["id"], customer, "CANCELLED", reason="Ordered by mistake")
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_reason"] == "Ordered by mistake"

    # Customer can't cancel once ACCEPTED; the restaurant can.
    order = await place()
    await move(client, order["id"], restaurant, "ACCEPTED")
    assert (await move(client, order["id"], customer, "CANCELLED")).status_code == 403
    assert (await move(client, order["id"], restaurant, "CANCELLED")).status_code == 200

    # Only admin can cancel when READY.
    order = await place()
    await move(client, order["id"], restaurant, "ACCEPTED")
    await move(client, order["id"], restaurant, "READY")
    assert (await move(client, order["id"], admin_token, "CANCELLED")).status_code == 200

    # Nobody can cancel after pickup, not even admin.
    order = await place()
    for status in ("ACCEPTED", "READY"):
        await move(client, order["id"], restaurant, status)
    await assign_rider(order["id"], world["rider"]["id"])
    await move(client, order["id"], world["rider"]["token"], "PICKED_UP")
    after_pickup = await move(client, order["id"], admin_token, "CANCELLED")
    assert after_pickup.status_code == 409
    assert after_pickup.json()["error"]["code"] == "INVALID_TRANSITION"


async def test_illegal_transitions(client, world, place, admin_token):  # I2.13
    restaurant = world["restaurant"]["token"]

    order = await place()
    skip = await move(client, order["id"], restaurant, "READY")
    assert skip.status_code == 409
    assert skip.json()["error"]["code"] == "INVALID_TRANSITION"

    await move(client, order["id"], restaurant, "CANCELLED")
    for status in ("PLACED", "ACCEPTED", "DELIVERED"):
        final = await move(client, order["id"], admin_token, status)
        assert final.status_code == 409


async def test_concurrent_status_change(client, world, place):  # I2.14
    order_id = (await place())["id"]
    token = world["restaurant"]["token"]

    results = await asyncio.gather(*[move(client, order_id, token, "ACCEPTED") for _ in range(2)])
    assert sorted(r.status_code for r in results) == [200, 409]
    accepted = [e for e in await events_of(order_id) if e[1] == "ACCEPTED"]
    assert len(accepted) == 1


async def test_delivery_is_required_and_kept(place, world):  # I2.1 (delivery stored)
    order = await place(menu_order(world["restaurant"], 1))
    assert order["delivery"] == DELIVERY
