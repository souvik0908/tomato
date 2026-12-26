"""
Account tables.

- users:          one row per account (any role). Holds login details.
- restaurants:    extra details for users with role "restaurant".
- riders:         extra details for users with role "rider".
- refresh_tokens: long-lived tokens used to get new access tokens.

A restaurant's or rider's profile row uses the SAME id as its user row,
so "restaurant id", "rider id" and "user id" are always the same UUID.
Customers and admins have no profile table (nothing extra to store yet).
"""

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utc_now() -> datetime:
    # Set in Python (not only by the database) so the value is available
    # right after insert without reloading the row.
    return datetime.now(UTC)


class Role(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('customer', 'restaurant', 'rider', 'admin')", name="users_role_valid"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Always stored lowercase, so login is case-insensitive.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )

    # Loaded together with the user when needed (None for other roles).
    restaurant: Mapped["Restaurant | None"] = relationship(back_populates="user", lazy="raise")
    rider: Mapped["Rider | None"] = relationship(back_populates="user", lazy="raise")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    address: Mapped[str] = mapped_column(String(500))
    # Pickup point. Riders are dispatched based on distance to this point.
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)

    user: Mapped[User] = relationship(back_populates="restaurant", lazy="raise")


class Rider(Base):
    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity >= 1", name="riders_capacity_positive"),
        # The database itself refuses to let a rider carry more than their capacity.
        CheckConstraint(
            "active_load >= 0 AND active_load <= capacity", name="riders_load_within_capacity"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Maximum number of orders the rider can carry at the same time.
    capacity: Mapped[int] = mapped_column(Integer)
    # Orders currently assigned to the rider and not yet delivered or cancelled.
    active_load: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    user: Mapped[User] = relationship(back_populates="rider", lazy="raise")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # We store only a SHA-256 hash of the token. If the database leaks,
    # the stored values can't be used to log in.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the token is used (rotated) or the user logs out.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
