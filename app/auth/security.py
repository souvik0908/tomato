"""
Low-level security helpers: password hashing and token creation/checking.

- Passwords are hashed with Argon2 (a slow, memory-hard hash built for passwords).
- Access tokens are JWTs signed with JWT_SECRET. They carry the user id and
  role, so checking a request needs no database lookup (fast, scales well).
- Refresh tokens are long random strings. Only their SHA-256 hash is stored.
"""

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from app.config import settings
from app.errors import AppError

_password_hasher = PasswordHasher()

JWT_ALGORITHM = "HS256"


# ---------- Passwords ----------

async def hash_password(password: str) -> str:
    # Hashing takes tens of milliseconds of CPU on purpose. Run it in a thread
    # so it doesn't block other requests on the event loop.
    return await asyncio.to_thread(_password_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    def check() -> bool:
        try:
            return _password_hasher.verify(password_hash, password)
        except VerificationError:
            return False

    return await asyncio.to_thread(check)


# A hash of a password nobody uses. Checked against when a login email doesn't
# exist, so "unknown email" takes as long as "wrong password". Otherwise the
# response time would reveal which emails have accounts.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("not-a-real-password")


async def waste_password_check(password: str) -> None:
    await verify_password(_DUMMY_PASSWORD_HASH, password)


# ---------- Access tokens (JWT) ----------

@dataclass(frozen=True)
class TokenUser:
    """Who is making the request, as read from a valid access token."""

    id: uuid.UUID
    role: str


def create_access_token(user_id: uuid.UUID, role: str, lifetime_minutes: int) -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=lifetime_minutes),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> TokenUser:
    """Returns the token's user, or raises a 401 AppError if the token is bad."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(401, "TOKEN_EXPIRED", "Access token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(401, "TOKEN_INVALID", "Access token is invalid") from exc

    try:
        user_id = uuid.UUID(claims["sub"])
    except ValueError as exc:
        raise AppError(401, "TOKEN_INVALID", "Access token is invalid") from exc

    return TokenUser(id=user_id, role=claims["role"])


# ---------- Refresh tokens ----------

def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    # A fast hash is fine here: the token is long and random, so it can't be guessed.
    return hashlib.sha256(token.encode()).hexdigest()
