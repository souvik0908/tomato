"""
payment_events table: every webhook event we have processed, keyed by the
provider's event id.

The event id is the primary key, so the same event can only be stored once.
That is what makes webhook processing idempotent: a re-delivered event finds
its row already there and changes nothing.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utc_now
from app.db import Base
from app.money import MONEY_PRECISION, MONEY_SCALE


class PaymentResult(StrEnum):
    """What processing an event did."""

    PAID = "PAID"  # the order is now paid
    ALREADY_PAID = "ALREADY_PAID"  # the order was paid by an earlier event
    ORDER_CANCELLED = "ORDER_CANCELLED"  # the order was cancelled; nothing changed
    IGNORED = "IGNORED"  # an event type we don't act on (e.g. payment.failed)


class PaymentEvent(Base):
    __tablename__ = "payment_events"

    # The provider's event id, e.g. "evt_123".
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    type: Mapped[str] = mapped_column(String(100))
    # No foreign key: ignored event types may name orders we don't have.
    order_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    result: Mapped[str] = mapped_column(String(20))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
