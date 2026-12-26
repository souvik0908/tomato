"""Integration tests for the payment webhook (TEST_CASES.md I3.1 to I3.13)."""

import asyncio
import json
import time
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.payments.models import PaymentEvent
from app.payments.signature import signature_header
from tests.helpers import auth, menu_order, order_headers, payment_event, send_webhook


async def stored_events(order_id: str) -> list[str]:
    async with SessionLocal() as session:
        rows = await session.scalars(
            select(PaymentEvent.result).where(PaymentEvent.order_id == uuid.UUID(order_id))
        )
        return list(rows)


async def event_exists(event_id: str) -> bool:
    async with SessionLocal() as session:
        return await session.get(PaymentEvent, event_id) is not None


@pytest.fixture
async def world(make_actors):
    actors = await make_actors(riders=0)
    return {"customer": actors["customers"][0], "restaurant": actors["restaurants"][0]}


@pytest.fixture
async def order(client, world):
    """An unpaid order for 1 x Chicken Biryani (total 250.0)."""
    response = await client.post(
        "/api/orders",
        json=menu_order(world["restaurant"], 1),
        headers=order_headers(world["customer"]["token"]),
    )
    assert response.status_code == 201
    return response.json()


async def get_order(client, world, order_id):
    response = await client.get(f"/api/orders/{order_id}", headers=auth(world["customer"]["token"]))
    return response.json()


async def test_payment_succeeds(client, world, order):  # I3.1
    response = await send_webhook(client, payment_event(order["id"], 250))  # integer amount

    assert response.status_code == 200
    assert response.json() == {"received": True, "duplicate": False, "result": "PAID"}
    assert (await get_order(client, world, order["id"]))["payment_status"] == "PAID"
    assert await stored_events(order["id"]) == ["PAID"]


async def test_same_event_redelivered(client, order):  # I3.2
    event = payment_event(order["id"], 250.0)
    await send_webhook(client, event)
    again = await send_webhook(client, event)

    assert again.status_code == 200
    assert again.json() == {"received": True, "duplicate": True, "result": "PAID"}
    assert await stored_events(order["id"]) == ["PAID"]


async def test_same_event_concurrently(client, world, order):  # I3.3
    event = payment_event(order["id"], 250.0)
    responses = await asyncio.gather(*[send_webhook(client, event) for _ in range(10)])

    assert {r.status_code for r in responses} == {200}
    assert sorted(r.json()["duplicate"] for r in responses) == [False] + [True] * 9
    assert await stored_events(order["id"]) == ["PAID"]
    assert (await get_order(client, world, order["id"]))["payment_status"] == "PAID"


async def test_bad_signature(client, world, order):  # I3.4
    event = payment_event(order["id"], 250.0)
    body = json.dumps(event).encode()

    missing = await client.post("/api/payments/webhook", content=body,
                                headers={"Content-Type": "application/json"})
    wrong_secret = await send_webhook(client, event, secret="whsec_wrong")
    tampered = await client.post(
        "/api/payments/webhook",
        content=body.replace(b"250.0", b"1.0"),
        headers={"Content-Type": "application/json",
                 "X-Signature": signature_header(settings.webhook_secret, body)},
    )
    # The signature is checked before the body's shape, so junk is still a 401.
    unsigned_junk = await client.post("/api/payments/webhook", json={"hello": "world"})
    for response in (missing, wrong_secret, tampered, unsigned_junk):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "INVALID_SIGNATURE"

    assert (await get_order(client, world, order["id"]))["payment_status"] == "UNPAID"
    assert await stored_events(order["id"]) == []


async def test_old_timestamp(client, order):  # I3.5
    response = await send_webhook(
        client, payment_event(order["id"], 250.0), timestamp=int(time.time()) - 600
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"


async def test_unknown_order(client):  # I3.6
    event = payment_event(str(uuid.uuid4()), 250.0)
    response = await send_webhook(client, event)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ORDER_NOT_FOUND"
    assert not await event_exists(event["id"])


async def test_wrong_amount(client, world, order):  # I3.7
    wrong = await send_webhook(client, payment_event(order["id"], 200, event_id="evt_fix_me"))
    assert wrong.status_code == 422
    error = wrong.json()["error"]
    assert error["code"] == "AMOUNT_MISMATCH"
    assert error["details"] == {"expected": 250.0, "received": 200.0}
    assert (await get_order(client, world, order["id"]))["payment_status"] == "UNPAID"

    # The rejected event wasn't stored, so the same id with the right amount works.
    fixed = await send_webhook(client, payment_event(order["id"], 250, event_id="evt_fix_me"))
    assert fixed.json() == {"received": True, "duplicate": False, "result": "PAID"}


async def test_other_event_type(client, world, order):  # I3.8
    event = payment_event(order["id"], 250.0, type="payment.failed")
    first = await send_webhook(client, event)
    again = await send_webhook(client, event)

    assert first.json() == {"received": True, "duplicate": False, "result": "IGNORED"}
    assert again.json() == {"received": True, "duplicate": True, "result": "IGNORED"}
    assert (await get_order(client, world, order["id"]))["payment_status"] == "UNPAID"


async def test_second_payment_new_event_id(client, order):  # I3.9
    await send_webhook(client, payment_event(order["id"], 250.0))
    second = await send_webhook(client, payment_event(order["id"], 250.0))

    assert second.json() == {"received": True, "duplicate": False, "result": "ALREADY_PAID"}
    assert sorted(await stored_events(order["id"])) == ["ALREADY_PAID", "PAID"]


async def test_payment_for_cancelled_order(client, world, order):  # I3.10
    cancel = await client.post(f"/api/orders/{order['id']}/status", json={"status": "CANCELLED"},
                               headers=auth(world["customer"]["token"]))
    assert cancel.status_code == 200

    response = await send_webhook(client, payment_event(order["id"], 250.0))
    assert response.json()["result"] == "ORDER_CANCELLED"
    after = await get_order(client, world, order["id"])
    assert (after["status"], after["payment_status"]) == ("CANCELLED", "UNPAID")


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"order_id": "to-fill"}, "body.data.amount"),
        ({"order_id": "abc", "amount": 250}, "body.data.order_id"),
    ],
)
async def test_malformed_data(client, order, data, field):  # I3.11
    if data["order_id"] == "to-fill":
        data = {**data, "order_id": order["id"]}
    event = {"id": "evt_bad", "type": "payment.succeeded", "data": data}

    response = await send_webhook(client, event)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert [e["field"] for e in error["details"]["errors"]] == [field]


async def test_accept_only_after_payment(client, world, order, admin_token):  # I3.12
    url = f"/api/orders/{order['id']}/status"
    for token in (world["restaurant"]["token"], admin_token):
        blocked = await client.post(url, json={"status": "ACCEPTED"}, headers=auth(token))
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "PAYMENT_REQUIRED"

    await send_webhook(client, payment_event(order["id"], 250.0))
    accepted = await client.post(
        url, json={"status": "ACCEPTED"}, headers=auth(world["restaurant"]["token"])
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"


async def test_new_orders_are_unpaid(order):  # I3.13
    assert order["payment_status"] == "UNPAID"
