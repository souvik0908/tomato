"""
Job queue (arq, on Redis).

The API and the services only ENQUEUE jobs here; the worker (app/worker.py)
runs them. This keeps slow or delayed work (like dispatching an order or
expiring an offer after 30 seconds) out of HTTP requests.

Job ids make enqueueing safe to repeat: while a job with the same id is
waiting or running, enqueueing it again does nothing. So many triggers for
the same order (READY, a rejected offer, the retry job) still mean one
dispatch at a time.
"""

import uuid
from datetime import datetime

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from app.config import settings

REDIS_SETTINGS = RedisSettings.from_dsn(settings.redis_url)

_pool: ArqRedis | None = None


async def get_queue() -> ArqRedis:
    """The shared queue connection, created on first use."""
    global _pool
    if _pool is None:
        _pool = await create_pool(REDIS_SETTINGS)
    return _pool


async def close_queue() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None


async def enqueue_dispatch(order_id: uuid.UUID) -> None:
    """Ask the worker to offer this order to the nearest free rider."""
    queue = await get_queue()
    await queue.enqueue_job("dispatch_order", str(order_id), _job_id=f"dispatch:{order_id}")


async def enqueue_offer_expiry(offer_id: uuid.UUID, expires_at: datetime) -> None:
    """Ask the worker to expire this offer (and move on) once its time is up."""
    queue = await get_queue()
    await queue.enqueue_job(
        "expire_offer", str(offer_id), _job_id=f"expire:{offer_id}", _defer_until=expires_at
    )
