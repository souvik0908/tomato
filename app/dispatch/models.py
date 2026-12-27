"""
offers table: every time an order is offered to a rider.

An order is offered to one rider at a time. The partial unique index
"one PENDING offer per order" is enforced by Postgres itself, so even two
dispatch workers running at the same moment can't offer the same order to
two riders.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utc_now
from app.db import Base


class OfferStatus(StrEnum):
    PENDING = "PENDING"  # waiting for the rider (until expires_at)
    ACCEPTED = "ACCEPTED"  # the rider took the order
    REJECTED = "REJECTED"  # the rider said no
    EXPIRED = "EXPIRED"  # no answer in time
    CANCELLED = "CANCELLED"  # no longer valid (order cancelled, or rider became full)


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CANCELLED')",
            name="offers_status_valid",
        ),
        Index(
            "offers_one_pending_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        # "This rider's pending offers": used by the offers list and capacity checks.
        Index("ix_offers_rider_status", "rider_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("riders.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20), default=OfferStatus.PENDING)
    # Rounds: every free rider in range is tried once per round. When all
    # have been tried, a new round starts and they can be offered again.
    round: Mapped[int] = mapped_column(Integer, default=1)
    # Rider's distance to the restaurant when offered.
    distance_meters: Mapped[float] = mapped_column(Float)
    # Batching: the order the rider already has, to be picked up on the same trip.
    batch_with_order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL")
    )
    # Surge: the rider was found through the extra surge radius.
    surge: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
