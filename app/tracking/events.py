"""
Publishing order updates for live tracking.

Whenever an order's status or rider changes, a small message goes out on the
Redis channel order:<id>:events. Every open tracking stream for that order
(on any API instance) receives it instantly; nobody polls the database.

This module only depends on Redis, so the orders and dispatch modules can
call it without import cycles.
"""

import json
import logging
import uuid

from redis.exceptions import RedisError

from app.redis_client import redis

logger = logging.getLogger(__name__)


def order_channel(order_id: uuid.UUID) -> str:
    """Redis Pub/Sub channel carrying one order's status and rider changes."""
    return f"order:{order_id}:events"


async def publish_order_update(
    order_id: uuid.UUID, status: str, rider_id: uuid.UUID | None
) -> None:
    """Tells tracking streams the order's current status and rider.

    Called after the change is committed. If Redis is unreachable the change
    still stands; only live viewers miss it (they see it on reconnect), so
    this logs instead of failing the request.
    """
    message = json.dumps({"status": status, "rider_id": str(rider_id) if rider_id else None})
    try:
        await redis.publish(order_channel(order_id), message)
    except RedisError:
        logger.warning("Could not publish tracking update for order %s", order_id, exc_info=True)
