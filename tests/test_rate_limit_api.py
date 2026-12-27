"""Integration tests for rate limiting (TEST_CASES.md I9.1 to I9.7).

Limits are lowered per test. Counters live in the test Redis, keyed by the
current minute, so each test uses fresh users or its own client IP, and
starts early in a minute so a window boundary can't reset the count midway.
"""

import asyncio
import random
import uuid

import httpx
import pytest
from redis.exceptions import RedisError

from app import rate_limit
from app.config import settings
from app.main import app
from tests.helpers import auth, payment_event, send_webhook


@pytest.fixture
def limits(monkeypatch):
    def _set(**per_minute: int) -> None:
        for group, value in per_minute.items():
            monkeypatch.setattr(settings, f"rate_limit_{group}_per_minute", value)

    return _set


@pytest.fixture(autouse=True)
async def fresh_window():
    """Waits for the next minute if this one is about to end."""
    left = rate_limit.seconds_until_next_window()
    if left < 10:
        await asyncio.sleep(left + 0.1)


def client_from_ip(ip: str | None = None) -> httpx.AsyncClient:
    """A test client whose requests come from their own IP address."""
    ip = ip or f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.{random.randint(1, 254)}"
    transport = httpx.ASGITransport(app=app, client=(ip, 5000))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def some_order() -> str:
    return f"/api/orders/{uuid.uuid4()}"


async def test_general_limit_per_user(client, register, limits):  # I9.1
    limits(default=3)
    alice = (await register("customer"))["access_token"]
    bob = (await register("customer"))["access_token"]

    for remaining in (2, 1, 0):
        response = await client.get(some_order(), headers=auth(alice))
        assert response.status_code == 404
        assert response.headers["X-RateLimit-Limit"] == "3"
        assert response.headers["X-RateLimit-Remaining"] == str(remaining)

    blocked = await client.get(some_order(), headers=auth(alice))
    assert blocked.status_code == 429
    error = blocked.json()["error"]
    assert error["code"] == "RATE_LIMITED"
    assert error["details"]["group"] == "general"
    assert error["details"]["limit_per_minute"] == 3
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert error["details"]["retry_after_seconds"] == int(blocked.headers["Retry-After"])
    assert blocked.headers["X-RateLimit-Remaining"] == "0"

    # Another user (same IP) has their own allowance.
    assert (await client.get(some_order(), headers=auth(bob))).status_code == 404


async def test_groups_are_counted_separately(client, register, limits):  # I9.2
    limits(pings=2, default=100)
    rider = await register("rider")
    token, rider_id = rider["access_token"], rider["user"]["id"]

    def ping():
        return client.post(f"/api/riders/{rider_id}/location", json={"lat": 22.5, "lng": 88.3},
                           headers=auth(token))

    assert [(await ping()).status_code for _ in range(3)] == [200, 200, 429]
    # Pings are used up, but everything else still works.
    me = await client.get("/api/auth/me", headers=auth(token))
    assert me.status_code == 200
    assert me.headers["X-RateLimit-Limit"] == "100"


async def test_login_limited_per_ip(register, limits):  # I9.3
    user = await register("customer")
    limits(auth=2)
    wrong = {"email": user["user"]["email"], "password": "wrong-password"}
    async with client_from_ip() as first, client_from_ip() as second:
        codes = [(await first.post("/api/auth/login", json=wrong)).status_code for _ in range(2)]
        assert codes == [401, 401]
        # Blocked now, whatever the email, and even with a valid token.
        other = {"email": "someone@example.com", "password": "x"}
        blocked = await first.post("/api/auth/login", json=other,
                                   headers=auth(user["access_token"]))
        assert blocked.status_code == 429
        assert blocked.json()["error"]["details"]["group"] == "auth"
        # A different IP isn't affected.
        assert (await second.post("/api/auth/login", json=wrong)).status_code == 401


async def test_without_a_token_counted_by_ip(limits):  # I9.4
    limits(default=2)
    async with client_from_ip() as anonymous:
        codes = [(await anonymous.get(some_order())).status_code for _ in range(2)]
        bad_token = await anonymous.get(some_order(), headers=auth("not-a-token"))
    assert codes == [401, 401]
    assert bad_token.status_code == 429  # a bad token counts against the IP too


async def test_not_limited(client, limits, monkeypatch):  # I9.5
    limits(default=1, auth=1)
    monkeypatch.setattr(settings, "eval_enabled", True)
    near = {"lat": 22.57, "lng": 88.36}
    responses = []
    for _ in range(3):
        responses.append(await send_webhook(client, payment_event(str(uuid.uuid4()), 10)))
        responses.append(await client.post("/api/eval/actors", json={"customers": 1, "near": near}))
        responses.append(await client.get("/health"))
        responses.append(await client.get("/openapi.json"))
    assert 429 not in {r.status_code for r in responses}
    assert all("X-RateLimit-Limit" not in r.headers for r in responses)


async def test_redis_down_lets_requests_through(limits, monkeypatch):  # I9.6
    limits(default=1)

    class BrokenRedis:
        def pipeline(self, transaction=True):
            raise RedisError("Redis is down")

    monkeypatch.setattr(rate_limit, "redis", BrokenRedis())
    async with client_from_ip() as anonymous:
        responses = [await anonymous.get(some_order()) for _ in range(3)]
    assert [r.status_code for r in responses] == [401, 401, 401]
    assert all("X-RateLimit-Limit" not in r.headers for r in responses)


async def test_switched_off(limits, monkeypatch):  # I9.7
    limits(default=1)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    async with client_from_ip() as anonymous:
        responses = [await anonymous.get(some_order()) for _ in range(3)]
    assert [r.status_code for r in responses] == [401, 401, 401]
    assert all("X-RateLimit-Limit" not in r.headers for r in responses)
