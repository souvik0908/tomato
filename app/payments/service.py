"""
Payment webhook processing (M6).

The signature is checked before this runs (see router). Then:

1. Event id already stored?  -> return the stored result (duplicate, 200).
2. Not payment.succeeded?    -> store it as IGNORED (200).
3. Unknown order?            -> 404, not stored, so the provider can retry later.
4. Amount != order total?    -> 422, not stored, order stays unpaid.
5. Mark the order PAID with one conditional UPDATE (only if UNPAID and not
   cancelled), and store the event, in one transaction.

Race safety: if the same event arrives twice at the same moment, both may get
past step 1. The order row lock makes the second UPDATE wait and then match
nothing, and the event id primary key makes the second insert a no-op, so the
second request just reports the first one's result as a duplicate.
"""

import uuid
from datetime import UTC, datetime

from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.orders.models import Order, PaymentStatus
from app.orders.state_machine import OrderStatus
from app.payments.models import PaymentEvent, PaymentResult
from app.payments.schemas import PAYMENT_SUCCEEDED, PaymentSucceededData, WebhookEvent


def _payment_data(event: WebhookEvent) -> PaymentSucceededData:
    """Validates `data` of a payment.succeeded event, reporting errors like any other 422."""
    try:
        return PaymentSucceededData.model_validate(event.data)
    except ValidationError as exc:
        raise RequestValidationError(
            [{**err, "loc": ("body", "data", *err["loc"])} for err in exc.errors()]
        ) from exc


def _order_id_or_none(data: dict) -> uuid.UUID | None:
    """Best-effort order id from an event we don't act on (only kept for reference)."""
    try:
        return uuid.UUID(str(data.get("order_id")))
    except ValueError:
        return None


async def _store(session: AsyncSession, event_row: dict) -> tuple[PaymentResult, bool]:
    """Stores the event and commits. If a concurrent request stored the same
    event id first, undoes our changes and returns that request's result."""
    inserted = await session.scalar(
        insert(PaymentEvent)
        .values(**event_row)
        .on_conflict_do_nothing(index_elements=[PaymentEvent.id])
        .returning(PaymentEvent.id)
    )
    if inserted is None:
        await session.rollback()
        winner = await session.get(PaymentEvent, event_row["id"])
        return PaymentResult(winner.result), True
    await session.commit()
    return PaymentResult(event_row["result"]), False


async def handle_event(session: AsyncSession, event: WebhookEvent) -> tuple[PaymentResult, bool]:
    """Processes one verified webhook event. Returns (result, duplicate)."""
    # 1. Seen before: nothing to do.
    stored = await session.get(PaymentEvent, event.id)
    if stored is not None:
        return PaymentResult(stored.result), True

    # 2. Event types we don't act on are still recorded, so re-deliveries are duplicates.
    if event.type != PAYMENT_SUCCEEDED:
        return await _store(session, {
            "id": event.id, "type": event.type, "result": PaymentResult.IGNORED,
            "order_id": _order_id_or_none(event.data), "amount": None,
        })

    data = _payment_data(event)

    # 3 and 4. The order must exist and the amount must match exactly.
    order = await session.get(Order, data.order_id)
    if order is None:
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
    if data.amount != order.total:
        raise AppError(
            422,
            "AMOUNT_MISMATCH",
            "The paid amount doesn't match the order total",
            {"expected": float(order.total), "received": float(data.amount)},
        )

    # 5. Mark paid, only if still unpaid and not cancelled.
    now = datetime.now(UTC)
    paid = await session.scalar(
        update(Order)
        .where(
            Order.id == order.id,
            Order.payment_status == PaymentStatus.UNPAID,
            Order.status != OrderStatus.CANCELLED,
        )
        .values(payment_status=PaymentStatus.PAID, paid_at=now, updated_at=now)
        .returning(Order.id)
    )
    if paid is not None:
        result = PaymentResult.PAID
    else:
        # Re-read to see why nothing matched (another event may have just paid it).
        await session.refresh(order)
        result = (
            PaymentResult.ALREADY_PAID
            if order.payment_status == PaymentStatus.PAID
            else PaymentResult.ORDER_CANCELLED
        )

    return await _store(session, {
        "id": event.id, "type": event.type, "result": result,
        "order_id": order.id, "amount": data.amount,
    })
