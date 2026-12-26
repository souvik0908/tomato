"""
Order tables.

- orders:       one row per order, with its current status, total and payment status.
- order_items:  the dishes in an order. Name and price are COPIED at order
                time, so later menu changes never alter past orders.
- order_events: a timeline of every status change (who, when, why). Used
                later to explain delays ("why is my order late?").
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.auth.models import utc_now
from app.db import Base
from app.money import MONEY_PRECISION, MONEY_SCALE

STATUS_CHECK = "status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED')"


class PaymentStatus(StrEnum):
    """Set to PAID by the payment webhook. It never goes back to UNPAID."""

    UNPAID = "UNPAID"
    PAID = "PAID"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(STATUS_CHECK, name="orders_status_valid"),
        CheckConstraint(
            "payment_status IN ('UNPAID', 'PAID')", name="orders_payment_status_valid"
        ),
        # The same customer can't use the same Idempotency-Key for two orders.
        # This is what makes order creation idempotent, even under concurrent retries.
        UniqueConstraint("customer_id", "idempotency_key", name="orders_idempotency_key_unique"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("restaurants.id"), index=True)
    # Set when a rider accepts the dispatch offer.
    rider_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("riders.id"), index=True)

    status: Mapped[str] = mapped_column(String(20), index=True)
    total: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    payment_status: Mapped[str] = mapped_column(
        String(10), default=PaymentStatus.UNPAID, server_default=PaymentStatus.UNPAID
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    delivery_lat: Mapped[float] = mapped_column(Float)
    delivery_lng: Mapped[float] = mapped_column(Float)
    delivery_address: Mapped[str] = mapped_column(String(500))

    idempotency_key: Mapped[str] = mapped_column(String(255))
    # SHA-256 of the request body, to spot the same key reused for a different order.
    request_hash: Mapped[str] = mapped_column(String(64))

    cancel_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )

    items: Mapped[list["OrderItem"]] = relationship(
        lazy="raise", cascade="all, delete-orphan", order_by="OrderItem.position"
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="order_items_quantity_positive"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    # Keeps the items in the order the customer listed them.
    position: Mapped[int] = mapped_column(Integer)
    # Null for free-form items, or if the menu item was deleted later.
    menu_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(200))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE))
    quantity: Mapped[int] = mapped_column(Integer)


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    # Null for the first event (order placed).
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    # Who made the change. Null actor_id means the system (e.g. the dispatch worker).
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_role: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, server_default=func.now()
    )
