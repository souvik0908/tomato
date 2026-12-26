"""
Account and token business logic.

This is the ONE place accounts and tokens are created. The register endpoint,
the admin seed and the eval hook all go through these functions.

Public functions that change data commit their own transaction.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.models import RefreshToken, Restaurant, Rider, Role, User
from app.auth.schemas import (
    CustomerRegister,
    RegisterRequest,
    RestaurantRegister,
    RiderRegister,
    TokenPair,
)
from app.auth.security import (
    create_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
    waste_password_check,
)
from app.config import settings
from app.errors import AppError

# ---------- Building accounts ----------

def build_account(data: RegisterRequest, password_hash: str) -> User:
    """Creates (in memory, not saved yet) a user plus its role's profile row."""
    user = User(
        id=uuid.uuid4(),
        email=data.email,
        password_hash=password_hash,
        role=data.role,
        name=data.name,
        phone=data.phone,
        restaurant=None,
        rider=None,
    )
    if isinstance(data, RestaurantRegister):
        user.restaurant = Restaurant(address=data.address, lat=data.lat, lng=data.lng)
    elif isinstance(data, RiderRegister):
        user.rider = Rider(capacity=data.capacity)
    elif not isinstance(data, CustomerRegister):
        raise ValueError(f"Unsupported role: {data.role}")
    return user


async def register(session: AsyncSession, data: RegisterRequest) -> tuple[User, TokenPair]:
    """Creates a new customer, restaurant or rider account and logs it in."""
    user = build_account(data, await hash_password(data.password))
    session.add(user)
    try:
        # flush sends the INSERT now, so a duplicate email fails here.
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(409, "EMAIL_TAKEN", "An account with this email already exists") from exc

    tokens = issue_tokens(session, user)
    await session.commit()
    return user, tokens


async def ensure_admin_exists(session: AsyncSession) -> None:
    """Creates the admin account from ADMIN_EMAIL / ADMIN_PASSWORD if it's missing.

    Runs at startup. Safe to run on many instances at once: ON CONFLICT DO NOTHING
    means only one insert wins and the others do nothing.

    If ADMIN_EMAIL already belongs to a non-admin account, startup fails loudly
    instead of silently running with no admin.
    """
    email = settings.admin_email.lower()
    existing_role = await session.scalar(select(User.role).where(User.email == email))
    if existing_role == Role.ADMIN:
        return
    if existing_role is not None:
        raise RuntimeError(
            f"ADMIN_EMAIL ({email}) already belongs to a '{existing_role}' account. "
            "Set ADMIN_EMAIL to an unused email."
        )

    await session.execute(
        insert(User)
        .values(
            id=uuid.uuid4(),
            email=email,
            password_hash=await hash_password(settings.admin_password),
            role=Role.ADMIN,
            name="Admin",
        )
        .on_conflict_do_nothing(index_elements=["email"])
    )
    await session.commit()


# ---------- Login and tokens ----------

def issue_tokens(
    session: AsyncSession, user: User, access_minutes: int | None = None
) -> TokenPair:
    """Creates an access token and a refresh token. The caller commits."""
    access_minutes = access_minutes or settings.jwt_access_minutes
    refresh_token = new_refresh_token()

    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh_token),
            expires_at=datetime.now(UTC) + timedelta(days=settings.jwt_refresh_days),
        )
    )
    return TokenPair(
        access_token=create_access_token(user.id, user.role, access_minutes),
        refresh_token=refresh_token,
        expires_in=access_minutes * 60,
    )


async def login(session: AsyncSession, email: str, password: str) -> tuple[User, TokenPair]:
    user = await session.scalar(
        select(User)
        .where(User.email == email)
        .options(selectinload(User.restaurant), selectinload(User.rider))
    )
    # "No such email" and "wrong password" give the same error AND take the
    # same time, so neither reveals which emails have accounts.
    if user is None:
        await waste_password_check(password)
        raise AppError(401, "INVALID_CREDENTIALS", "Email or password is incorrect")
    if not await verify_password(user.password_hash, password):
        raise AppError(401, "INVALID_CREDENTIALS", "Email or password is incorrect")

    tokens = issue_tokens(session, user)
    await session.commit()
    return user, tokens


async def refresh(session: AsyncSession, refresh_token: str) -> TokenPair:
    """Swaps a valid refresh token for a new access + refresh token (rotation).

    The old refresh token is revoked in a single conditional UPDATE, so if the
    same token is sent twice at the same time, only one request succeeds.
    """
    now = datetime.now(UTC)
    user_id = await session.scalar(
        update(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_refresh_token(refresh_token),
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .values(revoked_at=now)
        .returning(RefreshToken.user_id)
    )
    if user_id is None:
        raise AppError(401, "REFRESH_TOKEN_INVALID", "Refresh token is invalid or expired")

    user = await session.get(User, user_id)
    if user is None:
        raise AppError(401, "REFRESH_TOKEN_INVALID", "Refresh token is invalid or expired")

    tokens = issue_tokens(session, user)
    await session.commit()
    return tokens


async def logout(session: AsyncSession, refresh_token: str) -> None:
    """Revokes the refresh token. Does nothing if it's unknown or already revoked."""
    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.token_hash == hash_refresh_token(refresh_token),
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    await session.commit()


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.scalar(
        select(User)
        .where(User.id == user_id)
        .options(selectinload(User.restaurant), selectinload(User.rider))
    )
    if user is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found")
    return user
