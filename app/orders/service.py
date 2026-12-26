"""
Order business logic: create (idempotent), view, and change status.

Race safety:
- Creating: a unique constraint on (customer_id, idempotency_key) means two
  concurrent requests with the same key can't both create an order. The loser
  gets the winner's order back.
- Changing status: one conditional UPDATE ("... WHERE status = <current>").
  If two people change the same order at the same moment, only one wins; the
  other gets 409 STATUS_CONFLICT instead of silently overwriting.

Dispatch hooks: READY queues a dispatch job; DELIVERED/CANCELLED free the
rider's slot; CANCELLED withdraws any pending offer.
Tracking hook: every status change is published to live tracking streams.
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.models import Restaurant, Role
from app.auth.security import TokenUser
from app.dispatch.service import cancel_pending_offers, release_rider
from app.errors import AppError
from app.menu.models import MenuItem
from app.money import round_money
from app.orders.models import Order, OrderEvent, OrderItem, PaymentStatus
from app.orders.schemas import MenuItemLine, OrderCreate
from app.orders.state_machine import OrderStatus, check_transition
from app.queue import enqueue_dispatch
from app.tracking.events import publish_order_update

# ---------- Loading and visibility ----------

async def _load_order(session: AsyncSession, order_id: uuid.UUID, fresh: bool = False):
    query = select(Order).where(Order.id == order_id).options(selectinload(Order.items))
    if fresh:
        # Re-read from the database even if this order is already in the session.
        query = query.execution_options(populate_existing=True)
    return await session.scalar(query)


def can_see(user: TokenUser, order: Order) -> bool:
    """Only people connected to an order (and admins) may see or change it."""
    if user.role == Role.ADMIN:
        return True
    connected_id = {
        Role.CUSTOMER: order.customer_id,
        Role.RESTAURANT: order.restaurant_id,
        Role.RIDER: order.rider_id,
    }.get(user.role)
    return connected_id is not None and connected_id == user.id


async def get_visible_order(session: AsyncSession, user: TokenUser, order_id: uuid.UUID) -> Order:
    order = await _load_order(session, order_id)
    # "Not yours" looks exactly like "doesn't exist", so order ids can't be probed.
    if order is None or not can_see(user, order):
        raise AppError(404, "ORDER_NOT_FOUND", "Order not found")
    return order


# ---------- Creating orders ----------

def hash_request(data: OrderCreate) -> str:
    """A fingerprint of the order request. Same content = same hash, whatever the key order."""
    canonical = json.dumps(data.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _find_by_key(session: AsyncSession, customer_id: uuid.UUID, key: str) -> Order | None:
    return await session.scalar(
        select(Order)
        .where(Order.customer_id == customer_id, Order.idempotency_key == key)
        .options(selectinload(Order.items))
    )


def _replay(existing: Order, request_hash: str) -> Order:
    """A retry with a known key: return the original order, unless the body changed."""
    if existing.request_hash != request_hash:
        raise AppError(
            409,
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used for a different order",
            {"order_id": str(existing.id)},
        )
    return existing


async def _build_items(
    session: AsyncSession, restaurant_id: uuid.UUID, lines: list
) -> list[OrderItem]:
    """Turns request lines into order items, taking prices from the menu where given.

    Rejects the whole order if any menu item is unknown, belongs to another
    restaurant, or is unavailable.
    """
    menu_ids = {line.menu_item_id for line in lines if isinstance(line, MenuItemLine)}
    menu: dict[uuid.UUID, MenuItem] = {}
    if menu_ids:
        result = await session.scalars(select(MenuItem).where(MenuItem.id.in_(menu_ids)))
        menu = {item.id: item for item in result}

    not_in_restaurant = sorted(
        str(i) for i in menu_ids if i not in menu or menu[i].restaurant_id != restaurant_id
    )
    unavailable = sorted(
        str(i) for i in menu_ids
        if i in menu and menu[i].restaurant_id == restaurant_id and not menu[i].is_available
    )
    details = {"not_in_restaurant": not_in_restaurant, "unavailable": unavailable}
    if not_in_restaurant:
        raise AppError(
            422, "ITEM_NOT_IN_RESTAURANT", "Some items are not on this restaurant's menu", details
        )
    if unavailable:
        raise AppError(422, "ITEM_UNAVAILABLE", "Some items are currently unavailable", details)

    items = []
    for position, line in enumerate(lines):
        if isinstance(line, MenuItemLine):
            dish = menu[line.menu_item_id]
            name, unit_price, menu_item_id = dish.name, dish.price, dish.id
        else:
            name, unit_price, menu_item_id = line.name, line.unit_price, None
        items.append(
            OrderItem(
                position=position,
                menu_item_id=menu_item_id,
                name=name,
                unit_price=unit_price,
                quantity=line.quantity,
            )
        )
    return items


async def create_order(
    session: AsyncSession, customer_id: uuid.UUID, idempotency_key: str, data: OrderCreate
) -> tuple[Order, bool]:
    """Places an order. Returns (order, replayed), where replayed=True means
    this key was seen before and the original order is returned unchanged."""
    request_hash = hash_request(data)

    existing = await _find_by_key(session, customer_id, idempotency_key)
    if existing is not None:
        return _replay(existing, request_hash), True

    if await session.get(Restaurant, data.restaurant_id) is None:
        raise AppError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found")

    items = await _build_items(session, data.restaurant_id, data.items)
    order = Order(
        id=uuid.uuid4(),
        customer_id=customer_id,
        restaurant_id=data.restaurant_id,
        status=OrderStatus.PLACED,
        total=round_money(sum((i.unit_price * i.quantity for i in items), Decimal("0"))),
        delivery_lat=data.delivery.lat,
        delivery_lng=data.delivery.lng,
        delivery_address=data.delivery.address,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        items=items,
    )
    session.add(order)
    try:
        await session.flush()
    except IntegrityError:
        # Another request with the same key won the race. Return its order.
        await session.rollback()
        existing = await _find_by_key(session, customer_id, idempotency_key)
        if existing is None:
            raise
        return _replay(existing, request_hash), True

    session.add(
        OrderEvent(
            order_id=order.id,
            from_status=None,
            to_status=OrderStatus.PLACED,
            actor_id=customer_id,
            actor_role=Role.CUSTOMER,
        )
    )
    await session.commit()
    return order, False


# ---------- Changing status ----------

async def change_status(
    session: AsyncSession,
    user: TokenUser,
    order_id: uuid.UUID,
    target: OrderStatus,
    reason: str | None = None,
) -> Order:
    # 1. The user must be connected to the order (its customer, restaurant,
    #    assigned rider) or be an admin. A rider who isn't assigned gets 404.
    order = await get_visible_order(session, user, order_id)
    current = OrderStatus(order.status)

    # 2. The change must be legal, and allowed for this role.
    check_transition(current, target, user.role)
    # A restaurant only starts cooking once the payment has succeeded (M6).
    # Checking before the UPDATE is safe: an order never goes from PAID back to UNPAID.
    if target == OrderStatus.ACCEPTED and order.payment_status != PaymentStatus.PAID:
        raise AppError(409, "PAYMENT_REQUIRED", "The order can't be accepted until it is paid")

    # 3. Apply it only if nobody changed the status in the meantime.
    changes = {"status": target, "updated_at": datetime.now(UTC)}
    if target == OrderStatus.CANCELLED:
        changes["cancel_reason"] = reason
    updated = (
        await session.execute(
            update(Order)
            .where(Order.id == order_id, Order.status == current)
            .values(**changes)
            .returning(Order.id, Order.rider_id)
        )
    ).one_or_none()
    if updated is None:
        await session.rollback()
        raise AppError(
            409, "STATUS_CONFLICT", "The order's status changed at the same time. Reload and retry."
        )

    # 4. Keep dispatch in step (same transaction). rider_id comes from the
    #    UPDATE itself, so a rider assigned a moment ago is seen too.
    if target == OrderStatus.CANCELLED:
        await cancel_pending_offers(session, order_id)
    if target in (OrderStatus.DELIVERED, OrderStatus.CANCELLED) and updated.rider_id:
        await release_rider(session, updated.rider_id)

    session.add(
        OrderEvent(
            order_id=order_id,
            from_status=current,
            to_status=target,
            actor_id=user.id,
            actor_role=user.role,
            reason=reason,
        )
    )
    await session.commit()

    # 5. Tell live tracking streams.
    await publish_order_update(order_id, target, updated.rider_id)

    # 6. Food is ready: the worker finds a rider (never inside this request).
    if target == OrderStatus.READY:
        await enqueue_dispatch(order_id)
    return await _load_order(session, order_id, fresh=True)
