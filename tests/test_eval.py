"""Integration tests for the eval test hook (TEST_CASES.md I1.10 to I1.14)."""

import jwt
import pytest

from app.auth.security import JWT_ALGORITHM
from app.config import settings
from app.geo import distance_meters
from tests.helpers import auth

NEAR = {"lat": 22.5726, "lng": 88.3639}


@pytest.fixture
def eval_enabled(monkeypatch):
    monkeypatch.setattr(settings, "eval_enabled", True)


async def test_eval_hook_disabled_returns_404(client, monkeypatch):  # I1.10
    monkeypatch.setattr(settings, "eval_enabled", False)
    response = await client.post(
        "/api/eval/actors", json={"riders": 1, "restaurants": 1, "customers": 1, "near": NEAR}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_eval_hook_creates_actors(client, eval_enabled):  # I1.11
    response = await client.post(
        "/api/eval/actors",
        json={"riders": 3, "restaurants": 2, "customers": 4, "near": NEAR, "rider_capacity": 2},
    )
    assert response.status_code == 200
    body = response.json()
    assert (len(body["riders"]), len(body["restaurants"]), len(body["customers"])) == (3, 2, 4)

    # Exact contract fields the graders rely on.
    for rider in body["riders"]:
        assert {"id", "token", "capacity"} <= rider.keys()
        assert rider["capacity"] == 2
    for actor in body["restaurants"] + body["customers"]:
        assert {"id", "token"} <= actor.keys()

    # Every token is a real, working token for the right role.
    for role, actors in (("rider", body["riders"]), ("restaurant", body["restaurants"]),
                         ("customer", body["customers"])):
        for actor in actors:
            me = await client.get("/api/auth/me", headers=auth(actor["token"]))
            assert me.status_code == 200
            assert me.json()["id"] == actor["id"]
            assert me.json()["role"] == role
            if role == "restaurant":
                place = me.json()["restaurant"]
                distance = distance_meters(NEAR["lat"], NEAR["lng"], place["lat"], place["lng"])
                assert distance <= settings.eval_spread_meters + 1


async def test_eval_tokens_use_eval_lifetime(client, eval_enabled):  # I1.12
    response = await client.post("/api/eval/actors", json={"customers": 1, "near": NEAR})
    token = response.json()["customers"][0]["token"]
    claims = jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALGORITHM])
    assert claims["exp"] - claims["iat"] == settings.eval_token_minutes * 60


@pytest.mark.parametrize(
    "body",
    [
        {"riders": -1, "near": NEAR},
        {"riders": 1},
        {"riders": 1, "near": NEAR, "rider_capacity": 0},
        {"riders": settings.eval_max_actors_per_type + 1, "near": NEAR},
        {"riders": 1, "near": {"lat": 90, "lng": 0}},
    ],
    ids=["negative-riders", "missing-near", "capacity-0", "over-max", "near-pole"],
)
async def test_eval_hook_validation(client, eval_enabled, body):  # I1.13
    response = await client.post("/api/eval/actors", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_eval_refresh_token_works(client, eval_enabled):  # I1.14
    response = await client.post("/api/eval/actors", json={"riders": 1, "near": NEAR})
    refresh_token = response.json()["riders"][0]["refresh_token"]
    refreshed = await client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
    assert refreshed.status_code == 200
