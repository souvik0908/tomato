"""
Dispatch (M4): offering READY orders to riders, and riders accepting them.

Flow:
1. An order becomes READY -> a dispatch job is queued (never done in the request).
2. dispatch_order picks a rider:
   - with batching on: first a rider who can take it on the way (see
     app/dispatch/batching.py), smallest detour first; otherwise the nearest
     IDLE rider (no orders, no open offer) around the restaurant (3 km, then
     5 km, then 8 km by default). Busy riders without a batch match are skipped.
   - with batching off: the nearest rider with room (active orders + pending
     offers < capacity), searching the same radii.
   - nobody found and the area is surging (more waiting orders than free
     riders, see app/dispatch/surge.py): also search SURGE_EXTRA_RADIUS_METERS.
3. The rider has OFFER_TIMEOUT_SECONDS to accept. If they reject, or the time
   runs out, the order is offered to the next rider. Riders who already had it
   this round are skipped; when everyone has been tried, a new round starts.
4. Nobody free? The order just waits. redispatch_waiting_orders runs every
   DISPATCH_RETRY_SECONDS and tries again for every READY order without a rider.

Race safety (never two riders for one order, never over capacity):
- Postgres allows only ONE pending offer per order (partial unique index),
  so parallel dispatch workers can't offer the same order twice.
- Creating an offer locks the order row and the rider row, so capacity is
  checked and the offer added without anyone else changing them in between.
- Accepting is one transaction of conditional updates: the offer must still be
  pending and not expired, the rider must be below capacity, and the order must
  still be READY without a rider. If any of these fails, nothing changes.
- Lock order is always order -> rider -> offer, so these can't deadlock.
"""

import uuid
from datetime import UTC, datetime, timedelta
from enum import Enum

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import Restaurant, Rider
from app.config import settings
from app.dispatch.batching import find_batch_matches
from app.dispatch.models import Offer, OfferStatus
from app.dispatch.surge import measure_surge
from app.errors import AppError
from app.orders.models import Order
from app.orders.state_machine import OrderStatus
from app.queue import enqueue_dispatch, enqueue_offer_expiry
from app.riders.service import NearbyRider, find_online_riders_near
from app.tracking.events import publish_order_update


class _Attempt(Enum):
    OFFERED = "offered"
    RIDER_BUSY = "rider busy"  # try the next rider
    ORDER_GONE = "order gone"  # stop: assigned, cancelled, or already offered elsewhere


# ---------- Creating offers ----------

async def dispatch_order(session: AsyncSession, order_id: uuid.UUID) -> Offer | None:
    """Offers a READY order to the nearest free rider.

    Safe to call any number of times, even at the same moment: it does nothing
    if the order isn't READY, already has a rider, or already has a pending offer.
    Returns the new offer, or None.
    """
    # Offers whose time ran out (but weren't expired yet) would block a new one.
    await session.execute(
        update(Offer)
        .where(
            Offer.order_id == order_id,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at <= func.now(),
        )
        .values(status=OfferStatus.EXPIRED)
    )
    await session.commit()

    row = (
        await session.execute(
            select(
                Order.status, Order.rider_id, Order.delivery_lat, Order.delivery_lng,
                Restaurant.lat, Restaurant.lng,
            )
            .join(Restaurant, Restaurant.id == Order.restaurant_id)
            .where(Order.id == order_id)
        )
    ).one_or_none()
    if row is None or row.status != OrderStatus.READY or row.rider_id is not None:
        return None
    if await _has_pending_offer(session, order_id):
        return None

    past = (
        await session.execute(select(Offer.rider_id, Offer.round).where(Offer.order_id == order_id))
    ).all()
    await session.commit()  # end this read-only transaction before locking rows

    current_round = max((r.round for r in past), default=1)
    tried = {r.rider_id for r in past if r.round == current_round}

    pickup, drop = (row.lat, row.lng), (row.delivery_lat, row.delivery_lng)
    offer = await _offer_to_best(session, order_id, pickup, drop, current_round, tried)
    if offer is None and tried:
        # Everyone free in range has had it this round: start a new round.
        offer = await _offer_to_best(session, order_id, pickup, drop, current_round + 1, set())
    if offer is not None:
        await enqueue_offer_expiry(offer.id, offer.expires_at)
    return offer


async def _has_pending_offer(session: AsyncSession, order_id: uuid.UUID) -> bool:
    return await session.scalar(
        select(
            exists().where(Offer.order_id == order_id, Offer.status == OfferStatus.PENDING)
        )
    )


async def _offer_to_best(
    session: AsyncSession,
    order_id: uuid.UUID,
    pickup: tuple[float, float],
    drop: tuple[float, float],
    round_no: int,
    skip: set[uuid.UUID],
) -> Offer | None:
    """Tries batch matches first (if batching is on), then riders nearest first,
    widening the radius step by step, then the surge radius if the area is surging."""
    checked = set(skip)

    async def try_rider(rider: NearbyRider, batch_with: uuid.UUID | None = None, surge=False):
        """Returns (stop, offer): stop once offered, or once the order is gone."""
        if rider.rider_id in checked:
            return False, None
        checked.add(rider.rider_id)
        attempt, offer = await _try_offer(session, order_id, rider, round_no, batch_with, surge)
        return attempt is not _Attempt.RIDER_BUSY, offer

    if settings.batching_enabled:
        for match in await find_batch_matches(session, order_id, pickup, drop):
            rider = NearbyRider(match.rider_id, match.distance_meters)
            stop, offer = await try_rider(rider, match.held_order_id)
            if stop:
                return offer

    for radius in settings.dispatch_radii_meters:
        for rider in await find_online_riders_near(*pickup, radius):
            stop, offer = await try_rider(rider)
            if stop:
                return offer

    # Nobody in the normal radii. In a surging area, look further out.
    if settings.surge_enabled and (await measure_surge(session, pickup)).surging:
        for rider in await find_online_riders_near(*pickup, settings.surge_extra_radius_meters):
            stop, offer = await try_rider(rider, surge=True)
            if stop:
                return offer
    return None


async def _try_offer(
    session: AsyncSession,
    order_id: uuid.UUID,
    candidate: NearbyRider,
    round_no: int,
    batch_with: uuid.UUID | None = None,
    surge: bool = False,
) -> tuple[_Attempt, Offer | None]:
    """Creates an offer for one rider, in one transaction, if they are free.
    `batch_with`: the order they hold, when this is a batched offer.
    `surge`: the rider was found through the surge radius."""
    try:
        # Lock the order: it can't be cancelled or assigned while we offer it.
        order = await session.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None or order.status != OrderStatus.READY or order.rider_id is not None:
            await session.rollback()
            return _Attempt.ORDER_GONE, None

        # Lock the rider: their capacity can't be used up by someone else meanwhile.
        rider = await session.scalar(
            select(Rider).where(Rider.id == candidate.rider_id).with_for_update()
        )
        if rider is None:  # a position in Redis that isn't a rider account
            await session.rollback()
            return _Attempt.RIDER_BUSY, None

        pending = await session.scalar(
            select(func.count()).where(
                Offer.rider_id == rider.id,
                Offer.status == OfferStatus.PENDING,
                Offer.expires_at > func.now(),
            )
        )
        if rider.active_load + pending >= rider.capacity or not await _fits(
            session, rider, pending, batch_with
        ):
            await session.rollback()
            return _Attempt.RIDER_BUSY, None

        # Database time, so "expired" means the same thing everywhere.
        db_now = await session.scalar(select(func.now()))
        offer = Offer(
            id=uuid.uuid4(),
            order_id=order_id,
            rider_id=rider.id,
            status=OfferStatus.PENDING,
            round=round_no,
            distance_meters=candidate.distance_meters,
            batch_with_order_id=batch_with,
            surge=surge,
            created_at=db_now,
            expires_at=db_now + timedelta(seconds=settings.offer_timeout_seconds),
        )
        session.add(offer)
        await session.commit()
        return _Attempt.OFFERED, offer
    except IntegrityError:
        # Another worker created a pending offer for this order first.
        await session.rollback()
        return _Attempt.ORDER_GONE, None


async def _fits(
    session: AsyncSession, rider: Rider, pending: int, batch_with: uuid.UUID | None
) -> bool:
    """With batching on, re-checked under the rider's lock: a batch rider still
    holds just that one order, not picked up; anyone else must be idle."""
    if not settings.batching_enabled:
        return True
    if pending:
        return False
    if batch_with is None:
        return rider.active_load == 0
    return rider.active_load == 1 and await session.scalar(
        select(exists().where(
            Order.id == batch_with,
            Order.rider_id == rider.id,
            Order.status == OrderStatus.READY,
        ))
    )


# ---------- Rider actions ----------

async def list_pending_offers(session: AsyncSession, rider_id: uuid.UUID) -> list[Offer]:
    result = await session.scalars(
        select(Offer)
        .where(
            Offer.rider_id == rider_id,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at > func.now(),
        )
        .order_by(Offer.created_at)
    )
    return list(result)


async def _own_offer(session: AsyncSession, rider_id: uuid.UUID, offer_id: uuid.UUID) -> Offer:
    offer = await session.get(Offer, offer_id)
    # Someone else's offer looks exactly like a missing one.
    if offer is None or offer.rider_id != rider_id:
        raise AppError(404, "OFFER_NOT_FOUND", "Offer not found")
    return offer


async def _raise_not_pending(session: AsyncSession, offer: Offer) -> None:
    """Explains why an offer can no longer be answered."""
    await session.refresh(offer)
    status = offer.status  # read before rollback, which clears loaded values
    await session.rollback()
    if status in (OfferStatus.PENDING, OfferStatus.EXPIRED):
        raise AppError(409, "OFFER_EXPIRED", "This offer has expired")
    raise AppError(
        409, "OFFER_NOT_PENDING", "This offer was already answered", {"status": status}
    )


async def accept_offer(session: AsyncSession, rider_id: uuid.UUID, offer_id: uuid.UUID) -> Offer:
    offer = await _own_offer(session, rider_id, offer_id)
    order_id = offer.order_id
    now = datetime.now(UTC)

    # Same lock order as dispatch (order, then rider), so the two can't deadlock.
    await session.execute(select(Order.id).where(Order.id == order_id).with_for_update())

    # 1. The offer must still be pending and within its time.
    taken = await session.scalar(
        update(Offer)
        .where(
            Offer.id == offer_id,
            Offer.rider_id == rider_id,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at > func.now(),
        )
        .values(status=OfferStatus.ACCEPTED, responded_at=now)
        .returning(Offer.id)
    )
    if taken is None:
        await _raise_not_pending(session, offer)

    # 2. The rider must have room.
    loaded = await session.scalar(
        update(Rider)
        .where(Rider.id == rider_id, Rider.active_load < Rider.capacity)
        .values(active_load=Rider.active_load + 1)
        .returning(Rider.id)
    )
    if loaded is None:
        await session.rollback()
        # The offer can't be accepted, so give the order to someone else now.
        await _close_offer(session, offer_id, OfferStatus.CANCELLED)
        await enqueue_dispatch(order_id)
        raise AppError(
            409, "RIDER_AT_CAPACITY", "You are already carrying as many orders as you can"
        )

    # 3. The order must still be waiting for a rider.
    assigned = await session.scalar(
        update(Order)
        .where(Order.id == order_id, Order.rider_id.is_(None), Order.status == OrderStatus.READY)
        .values(rider_id=rider_id, updated_at=now)
        .returning(Order.id)
    )
    if assigned is None:
        await session.rollback()
        raise AppError(409, "ORDER_UNAVAILABLE", "This order no longer needs a rider")

    await session.commit()
    await publish_order_update(order_id, OrderStatus.READY, rider_id)
    await session.refresh(offer)
    return offer


async def reject_offer(session: AsyncSession, rider_id: uuid.UUID, offer_id: uuid.UUID) -> Offer:
    offer = await _own_offer(session, rider_id, offer_id)
    rejected = await session.scalar(
        update(Offer)
        .where(
            Offer.id == offer_id,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at > func.now(),
        )
        .values(status=OfferStatus.REJECTED, responded_at=datetime.now(UTC))
        .returning(Offer.id)
    )
    if rejected is None:
        await _raise_not_pending(session, offer)
    await session.commit()
    await enqueue_dispatch(offer.order_id)
    await session.refresh(offer)
    return offer


async def _close_offer(session: AsyncSession, offer_id: uuid.UUID, status: OfferStatus) -> None:
    await session.execute(
        update(Offer)
        .where(Offer.id == offer_id, Offer.status == OfferStatus.PENDING)
        .values(status=status, responded_at=datetime.now(UTC))
    )
    await session.commit()


# ---------- Worker jobs ----------

async def expire_offer(session: AsyncSession, offer_id: uuid.UUID) -> None:
    """Runs when an offer's time is up: expire it and offer the order to the next rider."""
    order_id = await session.scalar(
        update(Offer)
        .where(
            Offer.id == offer_id,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at <= func.now(),
        )
        .values(status=OfferStatus.EXPIRED)
        .returning(Offer.order_id)
    )
    await session.commit()
    if order_id is not None:
        await dispatch_order(session, order_id)


async def redispatch_waiting_orders(session: AsyncSession) -> list[uuid.UUID]:
    """Runs every DISPATCH_RETRY_SECONDS. Queues a dispatch for every READY order
    that has no rider and no pending offer: nobody was free before, or a job was
    lost (e.g. the worker restarted). Returns the orders it queued."""
    await session.execute(
        update(Offer)
        .where(Offer.status == OfferStatus.PENDING, Offer.expires_at <= func.now())
        .values(status=OfferStatus.EXPIRED)
    )
    await session.commit()

    waiting = await session.scalars(
        select(Order.id).where(
            Order.status == OrderStatus.READY,
            Order.rider_id.is_(None),
            ~exists().where(Offer.order_id == Order.id, Offer.status == OfferStatus.PENDING),
        )
    )
    order_ids = list(waiting)
    await session.commit()
    for order_id in order_ids:
        await enqueue_dispatch(order_id)
    return order_ids


# ---------- Used by order status changes ----------

async def release_rider(session: AsyncSession, rider_id: uuid.UUID) -> None:
    """The rider's order was delivered or cancelled: free one slot.
    Part of the caller's transaction (the caller commits)."""
    await session.execute(
        update(Rider)
        .where(Rider.id == rider_id, Rider.active_load > 0)
        .values(active_load=Rider.active_load - 1)
    )


async def cancel_pending_offers(session: AsyncSession, order_id: uuid.UUID) -> None:
    """The order was cancelled: its pending offer disappears from the rider's list.
    Part of the caller's transaction (the caller commits)."""
    await session.execute(
        update(Offer)
        .where(Offer.order_id == order_id, Offer.status == OfferStatus.PENDING)
        .values(status=OfferStatus.CANCELLED, responded_at=datetime.now(UTC))
    )
