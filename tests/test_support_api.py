"""Integration tests for AI support and the ops delay list (TEST_CASES.md I7.1 to I7.12).

No test ever calls a real LLM: an autouse fixture turns the LLM off, and the
LLM tests install a scripted fake model instead.
"""

import copy
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, update

from app.config import settings
from app.db import SessionLocal
from app.dispatch.models import Offer
from app.orders.models import Order, OrderEvent
from app.redis_client import redis
from app.riders.service import LAST_SEEN_KEY, record_ping
from app.support import llm
from app.support.llm import Reply, ToolCall
from tests.helpers import auth, lonely_spot, north_of, order_headers, pay
from tests.test_dispatch_api import answer, dispatch, move

ASK = "/api/support/ask"

# ---------- Fake LLM ----------


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """Even with a key in .env, tests never reach a real LLM."""
    monkeypatch.setattr(settings, "openai_api_key", "")

    async def unexpected(*args, **kwargs):
        raise AssertionError("the LLM was called while disabled")

    monkeypatch.setattr(llm, "chat", unexpected)


class FakeModel:
    """Plays back scripted replies and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent: list[list[dict]] = []

    async def chat(self, messages, tools):
        self.sent.append(copy.deepcopy(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def fake_llm(monkeypatch):
    def _install(*replies) -> FakeModel:
        model = FakeModel(replies)
        monkeypatch.setattr(settings, "openai_api_key", "test-key")
        monkeypatch.setattr(llm, "chat", model.chat)
        return model

    return _install


def calls(*names: str) -> Reply:
    return Reply(
        content=None,
        tool_calls=[ToolCall(id=f"call_{i}", name=n, arguments="{}") for i, n in enumerate(names)],
    )


def says(text: str) -> Reply:
    return Reply(content=text)


# ---------- Scene helpers ----------


@pytest.fixture
def scene(make_actors):
    """One restaurant, customer and rider around a random spot; the rider is
    online 500 m from the restaurant."""

    async def _make() -> dict:
        lat, lng = lonely_spot()
        actors = await make_actors(riders=1, near={"lat": lat, "lng": lng})
        restaurant = actors["restaurants"][0]
        spot = north_of(restaurant["lat"], restaurant["lng"], -500)
        await record_ping(uuid.UUID(actors["riders"][0]["id"]), *spot)
        return actors

    return _make


async def new_order(client, actors: dict, paid: bool = True) -> str:
    restaurant, customer = actors["restaurants"][0], actors["customers"][0]
    lat, lng = north_of(restaurant["lat"], restaurant["lng"], 2000)
    body = {
        "restaurant_id": restaurant["id"],
        "items": [{"menu_item_id": restaurant["menu"][0]["id"], "quantity": 2}],
        "delivery": {"lat": lat, "lng": lng, "address": "Support Street"},
    }
    response = await client.post("/api/orders", json=body, headers=order_headers(customer["token"]))
    assert response.status_code == 201, response.text
    if paid:
        await pay(client, response.json())
    return response.json()["id"]


async def to_status(client, actors: dict, order_id: str, status: str) -> None:
    """Moves a paid order forward to `status`, through dispatch where needed."""
    restaurant, rider = actors["restaurants"][0], actors["riders"][0]
    steps = ["ACCEPTED", "READY", "ASSIGNED", "PICKED_UP", "DELIVERED"]
    for step in steps[: steps.index(status) + 1]:
        if step == "ASSIGNED":
            offer = await dispatch(order_id)
            assert (await answer(client, rider, offer.id)).status_code == 200
        else:
            token = restaurant["token"] if step in ("ACCEPTED", "READY") else rider["token"]
            assert (await move(client, order_id, token, step)).status_code == 200


async def backdate(order_id: str, minutes: float) -> None:
    """Pretends everything about the order happened `minutes` earlier."""
    shift = timedelta(minutes=minutes)
    oid = uuid.UUID(order_id)
    async with SessionLocal() as session:
        await session.execute(
            update(Order).where(Order.id == oid).values(
                created_at=Order.created_at - shift,
                paid_at=Order.paid_at - shift,
            )
        )
        await session.execute(
            update(OrderEvent).where(OrderEvent.order_id == oid)
            .values(created_at=OrderEvent.created_at - shift)
        )
        await session.execute(
            update(Offer).where(Offer.order_id == oid).values(
                created_at=Offer.created_at - shift,
                responded_at=Offer.responded_at - shift,
                expires_at=func.least(Offer.expires_at, func.now()),
            )
        )
        await session.commit()


async def ask(client, token: str, order_id: str, question: str = "Where is my order?", **extra):
    return await client.post(
        ASK, json={"order_id": order_id, "question": question, **extra}, headers=auth(token)
    )


# ---------- Access ----------


async def test_who_may_ask(client, scene, admin_token):  # I7.1
    actors, other = await scene(), await scene()
    order_id = await new_order(client, actors)

    no_token = await client.post(ASK, json={"order_id": order_id, "question": "where?"})
    assert no_token.status_code == 401

    for token in (other["customers"][0]["token"], actors["riders"][0]["token"]):
        response = await ask(client, token, order_id)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "ORDER_NOT_FOUND"

    unknown = await ask(client, admin_token, str(uuid.uuid4()))
    assert unknown.status_code == 404

    for token in (actors["customers"][0]["token"], actors["restaurants"][0]["token"], admin_token):
        assert (await ask(client, token, order_id)).status_code == 200


# ---------- Without an LLM ----------


async def test_templated_answer_without_llm(client, scene):  # I7.2
    actors = await scene()
    order_id = await new_order(client, actors)
    await to_status(client, actors, order_id, "ACCEPTED")

    response = await ask(client, actors["customers"][0]["token"], order_id)

    assert response.status_code == 200
    body = response.json()
    assert body["answered_by"] == "fallback"
    assert body["order_id"] == order_id
    assert body["status"] == "ACCEPTED"
    assert body["answer"].endswith("is preparing your order.")
    assert body["tools_used"] == ["get_order_status", "get_rider_location"]
    assert body["delay"] == {"late": False, "reason": "ON_TIME", "stage": "cooking",
                             "minutes_in_stage": 0.0, "limit_minutes": 20.0}
    assert body["eta_seconds"] is None


async def test_why_late_without_llm(client, scene):  # I7.3
    actors = await scene()
    order_id = await new_order(client, actors, paid=False)
    await backdate(order_id, 15)

    response = await ask(client, actors["customers"][0]["token"], order_id, "Why is it late?")

    body = response.json()
    assert body["delay"]["late"] is True
    assert body["delay"]["reason"] == "PAYMENT_PENDING"
    assert body["answer"].startswith("We haven't received the payment yet")
    assert "classify_delay" in body["tools_used"]


async def test_eta_once_a_rider_is_assigned(client, scene):  # I7.4
    actors = await scene()
    order_id = await new_order(client, actors)
    await to_status(client, actors, order_id, "ASSIGNED")

    body = (await ask(client, actors["customers"][0]["token"], order_id)).json()

    assert body["status"] == "READY"
    assert body["eta_seconds"] > 0
    assert body["answer"].startswith("A rider is on the way to the restaurant")
    assert f"about {-(-body['eta_seconds'] // 60)} minutes" in body["answer"]


# ---------- With an LLM ----------


async def test_llm_answers_through_tools(client, scene, fake_llm):  # I7.5
    actors = await scene()
    order_id = await new_order(client, actors)
    await to_status(client, actors, order_id, "PICKED_UP")
    model = fake_llm(
        calls("get_order_status", "get_rider_location"),
        says("Your rider has your food and will arrive in about 8 minutes."),
    )

    body = (await ask(client, actors["customers"][0]["token"], order_id)).json()

    assert body["answered_by"] == "llm"
    assert body["answer"] == "Your rider has your food and will arrive in about 8 minutes."
    assert body["tools_used"] == ["get_order_status", "get_rider_location"]
    assert body["status"] == "PICKED_UP"

    # The second turn got real data from the tools.
    system, question, _, status_result, rider_result = model.sent[1]
    assert system["role"] == "system" and "customer" in system["content"]
    assert question == {"role": "user", "content": "Where is my order?"}
    assert json.loads(status_result["content"])["status"] == "PICKED_UP"
    assert json.loads(status_result["content"])["order_id"] == order_id
    assert json.loads(rider_result["content"])["eta_seconds"] == body["eta_seconds"]


async def test_invented_status_is_replaced(client, scene, fake_llm):  # I7.6
    actors = await scene()
    order_id = await new_order(client, actors)
    await to_status(client, actors, order_id, "ACCEPTED")
    fake_llm(calls("get_order_status"), says("Great news, your order has been delivered!"))

    body = (await ask(client, actors["customers"][0]["token"], order_id)).json()

    assert body["answered_by"] == "fallback"
    assert body["answer"].endswith("is preparing your order.")
    assert body["status"] == "ACCEPTED"


async def test_llm_failure_falls_back(client, scene, fake_llm):  # I7.7
    actors = await scene()
    order_id = await new_order(client, actors)
    fake_llm(TimeoutError("LLM took too long"))

    response = await ask(client, actors["customers"][0]["token"], order_id)

    assert response.status_code == 200
    assert response.json()["answered_by"] == "fallback"
    assert response.json()["answer"] == (
        "Your order is paid and waiting for the restaurant to accept it."
    )


async def test_endless_tool_calls_fall_back(client, scene, fake_llm, monkeypatch):  # I7.8
    monkeypatch.setattr(settings, "support_max_tool_rounds", 3)
    actors = await scene()
    order_id = await new_order(client, actors)
    model = fake_llm(*[calls("get_order_timeline")] * 5)

    body = (await ask(client, actors["customers"][0]["token"], order_id)).json()

    assert len(model.sent) == 3
    assert body["answered_by"] == "fallback"


async def test_conversation_history(client, scene, fake_llm):  # I7.9
    actors = await scene()
    order_id = await new_order(client, actors)
    history = [
        {"role": "user", "content": "Where is my order?"},
        {"role": "assistant", "content": "It's being prepared."},
    ]
    model = fake_llm(calls("classify_delay", "no_such_tool"), says("It's on schedule."))

    body = (await ask(
        client, actors["customers"][0]["token"], order_id, "And is it late?", history=history
    )).json()

    first_turn = model.sent[0]
    assert [m["role"] for m in first_turn] == ["system", "user", "assistant", "user"]
    assert first_turn[1:3] == history
    assert first_turn[3]["content"] == "And is it late?"
    unknown_tool = json.loads(model.sent[1][-1]["content"])
    assert "Unknown tool" in unknown_tool["error"]
    assert body["tools_used"] == ["classify_delay"]

    too_long = [{"role": "user", "content": "hi"}] * (settings.support_max_history + 1)
    rejected = await ask(client, actors["customers"][0]["token"], order_id, history=too_long)
    assert rejected.status_code == 422


# ---------- Ops: late orders ----------


async def late_list(client, token: str, **params):
    response = await client.get("/api/admin/delays", params=params, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def test_admin_delays(client, scene, admin_token):  # I7.10
    actors = await scene()
    unpaid = await new_order(client, actors, paid=False)
    cooking = await new_order(client, actors)
    on_time = await new_order(client, actors)
    delivered = await new_order(client, actors)
    await to_status(client, actors, cooking, "ACCEPTED")
    await to_status(client, actors, delivered, "DELIVERED")
    await backdate(unpaid, 12)  # 2 min over the 10 min limit
    await backdate(cooking, 40)  # 20 min over
    await backdate(delivered, 300)

    body = await late_list(client, admin_token)
    mine = {o["order_id"]: o for o in body["orders"]}

    assert mine[unpaid]["reason"] == "PAYMENT_PENDING"
    assert mine[cooking]["reason"] == "KITCHEN_SLOW"
    assert mine[cooking]["stage"] == "cooking" and mine[cooking]["limit_minutes"] == 20
    assert mine[cooking]["restaurant_id"] == actors["restaurants"][0]["id"]
    assert on_time not in mine and delivered not in mine
    ids = [o["order_id"] for o in body["orders"]]
    assert ids.index(cooking) < ids.index(unpaid)  # most overdue first
    assert body["count"] >= 2

    only_kitchen = await late_list(client, admin_token, reason="KITCHEN_SLOW")
    assert {o["reason"] for o in only_kitchen["orders"]} == {"KITCHEN_SLOW"}
    assert len((await late_list(client, admin_token, limit=1))["orders"]) == 1


async def test_rider_reasons(client, scene, admin_token):  # I7.11
    declined_actors, offline_actors = await scene(), await scene()

    declined = await new_order(client, declined_actors)
    await to_status(client, declined_actors, declined, "READY")
    offer = await dispatch(declined)
    rider = declined_actors["riders"][0]
    assert (await answer(client, rider, offer.id, "reject")).status_code == 200
    await backdate(declined, 8)

    offline = await new_order(client, offline_actors)
    await to_status(client, offline_actors, offline, "ASSIGNED")
    await backdate(offline, 15)
    await redis.zrem(LAST_SEEN_KEY, offline_actors["riders"][0]["id"])

    mine = {o["order_id"]: o for o in (await late_list(client, admin_token))["orders"]}
    assert mine[declined]["reason"] == "RIDER_OFFERS_DECLINED"
    assert mine[offline]["reason"] == "RIDER_OFFLINE"
    assert mine[offline]["rider_id"] == offline_actors["riders"][0]["id"]


async def test_delays_are_admin_only(client, scene, admin_token):  # I7.12
    actors = await scene()
    for token in (actors["customers"][0]["token"], actors["restaurants"][0]["token"]):
        response = await client.get("/api/admin/delays", headers=auth(token))
        assert response.status_code == 403
    assert (await client.get("/api/admin/delays")).status_code == 401
    for params in ({"reason": "BORED"}, {"limit": 0}, {"limit": 501}):
        bad = await client.get("/api/admin/delays", params=params, headers=auth(admin_token))
        assert bad.status_code == 422
