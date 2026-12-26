"""Unit tests for auth helpers, geo helpers and role checks (TEST_CASES.md U1.1 to U1.9)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

import httpx
import jwt
import pytest
from fastapi import Depends, FastAPI

from app.auth.dependencies import require_roles
from app.auth.models import Role
from app.auth.security import (
    JWT_ALGORITHM,
    TokenUser,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.config import settings
from app.errors import AppError, register_error_handlers
from app.geo import distance_meters, random_point_near
from tests.helpers import auth, unique_email


async def test_password_hash_and_verify():  # U1.1
    hashed = await hash_password("secret123")
    assert hashed != "secret123"
    assert await verify_password(hashed, "secret123") is True
    assert await verify_password(hashed, "wrong") is False


def test_access_token_round_trip():  # U1.2
    user_id = uuid.uuid4()
    token = create_access_token(user_id, "rider", 15)
    user = decode_access_token(token)
    assert user.id == user_id
    assert user.role == "rider"


def test_expired_access_token_is_rejected():  # U1.3
    token = create_access_token(uuid.uuid4(), "rider", -1)
    with pytest.raises(AppError) as error:
        decode_access_token(token)
    assert (error.value.status_code, error.value.code) == (401, "TOKEN_EXPIRED")


@pytest.mark.parametrize(
    "token",
    [
        jwt.encode(
            {"sub": str(uuid.uuid4()), "role": "admin",
             "exp": datetime.now(UTC) + timedelta(minutes=5)},
            "a-completely-different-secret-of-32-plus-bytes",
            algorithm=JWT_ALGORITHM,
        ),
        "not-a-token",
        jwt.encode(
            {"sub": "not-a-uuid", "role": "admin",
             "exp": datetime.now(UTC) + timedelta(minutes=5)},
            settings.jwt_secret,
            algorithm=JWT_ALGORITHM,
        ),
    ],
    ids=["wrong-secret", "garbage", "sub-not-a-uuid"],
)
def test_invalid_access_token_is_rejected(token):  # U1.4
    with pytest.raises(AppError) as error:
        decode_access_token(token)
    assert (error.value.status_code, error.value.code) == (401, "TOKEN_INVALID")


def test_refresh_token_hash():  # U1.5
    assert hash_refresh_token("abc") == hash_refresh_token("abc")
    assert hash_refresh_token("abc") != hash_refresh_token("abd")
    assert len(hash_refresh_token("abc")) == 64


def test_random_points_stay_within_radius():  # U1.6
    for _ in range(500):
        lat, lng = random_point_near(22.57, 88.36, 2000)
        assert distance_meters(22.57, 88.36, lat, lng) <= 2000 + 1  # 1 m rounding slack


@pytest.mark.parametrize("pole", [90, -90])
def test_random_point_near_rejects_poles(pole):  # U1.10
    with pytest.raises(ValueError):
        random_point_near(pole, 0, 2000)


def test_distance_meters():  # U1.7
    # One degree along the equator or a meridian is about 111,195 m on this Earth model.
    assert distance_meters(0, 0, 1, 0) == pytest.approx(111_195, rel=0.001)
    assert distance_meters(0, 0, 0, 1) == pytest.approx(111_195, rel=0.001)
    assert distance_meters(22.57, 88.36, 22.57, 88.36) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"role": "restaurant", "address": "x", "lng": 88.3},  # restaurant without lat
        {"role": "rider", "capacity": 6},  # capacity above 5
        {"role": "customer", "phone": "+919876543210", "password": "short"},  # password < 8
        {"role": "customer", "phone": "+919876543210", "email": "not-an-email"},
        {"role": "admin"},  # admins can't self-register
    ],
    ids=["restaurant-no-lat", "rider-capacity-6", "short-password", "bad-email", "admin"],
)
async def test_register_validation(client, changes):  # U1.8
    body = {"email": unique_email(), "password": "password123", "name": "X", **changes}
    response = await client.post("/api/auth/register", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_require_roles():  # U1.9
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/riders-only")
    async def riders_only(user: Annotated[TokenUser, Depends(require_roles(Role.RIDER))]):
        return {"ok": True}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        customer = create_access_token(uuid.uuid4(), "customer", settings.jwt_access_minutes)
        rider = create_access_token(uuid.uuid4(), "rider", settings.jwt_access_minutes)

        forbidden = await c.get("/riders-only", headers=auth(customer))
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "FORBIDDEN"

        assert (await c.get("/riders-only", headers=auth(rider))).status_code == 200

        missing = await c.get("/riders-only")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "AUTH_REQUIRED"
