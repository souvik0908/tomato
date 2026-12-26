"""Integration tests for the auth endpoints (TEST_CASES.md I1.1 to I1.9)."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.auth.models import User
from app.auth.security import create_access_token
from app.auth.service import ensure_admin_exists
from app.config import settings
from app.db import SessionLocal
from tests.helpers import auth, unique_email


async def test_register_each_role(register):  # I1.1
    customer = await register("customer")
    assert customer["user"]["role"] == "customer"
    assert customer["user"]["phone"] == "+919876543210"

    restaurant = await register("restaurant")
    assert restaurant["user"]["restaurant"] == {
        "address": "1 Park Street", "lat": 22.5526, "lng": 88.3520
    }

    rider = await register("rider", capacity=3)
    assert rider["user"]["rider"] == {"capacity": 3}

    for body in (customer, restaurant, rider):
        assert body["access_token"] and body["refresh_token"]
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == settings.jwt_access_minutes * 60


async def test_duplicate_email_is_rejected_case_insensitively(client, register):  # I1.2
    email = unique_email("dup")
    await register("customer", email=email.upper())

    response = await client.post(
        "/api/auth/register",
        json={"role": "customer", "email": email, "password": "password123",
              "name": "Again", "phone": "+919876543210"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_TAKEN"

    async with SessionLocal() as session:
        count = await session.scalar(select(func.count()).where(User.email == email))
    assert count == 1


async def test_login(client, register):  # I1.3
    user = await register("customer")
    email = user["user"]["email"]

    ok = await client.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert ok.status_code == 200
    assert ok.json()["user"]["id"] == user["user"]["id"]
    assert ok.json()["access_token"]

    wrong_password = await client.post(
        "/api/auth/login", json={"email": email, "password": "nope-nope"}
    )
    unknown_email = await client.post(
        "/api/auth/login", json={"email": unique_email(), "password": "password123"}
    )
    for response in (wrong_password, unknown_email):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert wrong_password.json() == unknown_email.json()


async def test_login_unknown_email_still_checks_a_password(client, monkeypatch):  # I1.15
    # An unknown email must cost a full password check, like a wrong password,
    # so response time doesn't reveal which emails exist.
    calls = []

    async def spy(password):
        calls.append(password)

    monkeypatch.setattr("app.auth.service.waste_password_check", spy)
    response = await client.post(
        "/api/auth/login", json={"email": unique_email(), "password": "guess123"}
    )
    assert response.status_code == 401
    assert calls == ["guess123"]


async def test_me(client, register):  # I1.4
    rider = await register("rider")
    response = await client.get("/api/auth/me", headers=auth(rider["access_token"]))
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == rider["user"]["id"]
    assert body["role"] == "rider"
    assert body["rider"] == {"capacity": 2}


async def test_protected_route_rejects_bad_tokens(client):  # I1.5
    missing = await client.get("/api/auth/me")
    garbage = await client.get("/api/auth/me", headers=auth("garbage"))
    expired = await client.get(
        "/api/auth/me", headers=auth(create_access_token(uuid.uuid4(), "customer", -1))
    )
    assert [r.status_code for r in (missing, garbage, expired)] == [401, 401, 401]
    assert [r.json()["error"]["code"] for r in (missing, garbage, expired)] == [
        "AUTH_REQUIRED", "TOKEN_INVALID", "TOKEN_EXPIRED"
    ]


async def test_refresh_rotates_tokens(client, register):  # I1.6
    r1 = (await register("customer"))["refresh_token"]

    first = await client.post("/api/auth/refresh", json={"refresh_token": r1})
    assert first.status_code == 200
    r2 = first.json()["refresh_token"]
    assert r2 != r1

    reused = await client.post("/api/auth/refresh", json={"refresh_token": r1})
    assert reused.status_code == 401
    assert reused.json()["error"]["code"] == "REFRESH_TOKEN_INVALID"

    second = await client.post("/api/auth/refresh", json={"refresh_token": r2})
    assert second.status_code == 200


async def test_concurrent_refresh_only_one_wins(client, register):  # I1.7
    token = (await register("customer"))["refresh_token"]

    responses = await asyncio.gather(
        *[client.post("/api/auth/refresh", json={"refresh_token": token}) for _ in range(5)]
    )
    assert sorted(r.status_code for r in responses) == [200, 401, 401, 401, 401]


async def test_logout_revokes_refresh_token(client, register):  # I1.8
    token = (await register("customer"))["refresh_token"]

    assert (await client.post("/api/auth/logout", json={"refresh_token": token})).status_code == 204
    after = await client.post("/api/auth/refresh", json={"refresh_token": token})
    assert after.status_code == 401
    assert (await client.post("/api/auth/logout", json={"refresh_token": token})).status_code == 204


async def test_admin_seed(client):  # I1.9
    async with SessionLocal() as session:
        await ensure_admin_exists(session)
        await ensure_admin_exists(session)
        admins = await session.scalar(
            select(func.count()).where(User.email == settings.admin_email.lower())
        )
    assert admins == 1

    response = await client.post(
        "/api/auth/login",
        json={"email": settings.admin_email, "password": settings.admin_password},
    )
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "admin"


async def test_admin_seed_fails_if_email_belongs_to_non_admin(register, monkeypatch):  # I1.16
    customer = await register("customer")
    monkeypatch.setattr(settings, "admin_email", customer["user"]["email"])

    async with SessionLocal() as session:
        with pytest.raises(RuntimeError, match="already belongs to a 'customer' account"):
            await ensure_admin_exists(session)
