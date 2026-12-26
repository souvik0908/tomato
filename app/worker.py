"""
Queue worker (arq): runs the jobs the API queues, plus scheduled jobs.

Run it as its own process:   uv run arq app.worker.WorkerSettings
or inside the API process by setting RUN_WORKER_IN_API=true (see app/main.py).
Several workers can run at once; each job runs on exactly one of them.

Jobs:
- dispatch_order(order_id)  offer a READY order to the nearest free rider
- expire_offer(offer_id)    queued with a delay; when an offer's time is up,
                            expire it and offer the order to the next rider
Scheduled:
- every DISPATCH_RETRY_SECONDS: dispatch READY orders still without a rider
- every 5 seconds: remove offline riders from Redis
"""

import asyncio
import uuid

from arq import cron, func
from arq.worker import Worker

from app.config import settings
from app.db import SessionLocal
from app.dispatch import service as dispatch
from app.queue import REDIS_SETTINGS
from app.riders.service import remove_offline_riders


async def dispatch_order_job(ctx, order_id: str) -> None:
    async with SessionLocal() as session:
        await dispatch.dispatch_order(session, uuid.UUID(order_id))


async def expire_offer_job(ctx, offer_id: str) -> None:
    async with SessionLocal() as session:
        await dispatch.expire_offer(session, uuid.UUID(offer_id))


async def redispatch_waiting_orders_job(ctx) -> None:
    async with SessionLocal() as session:
        await dispatch.redispatch_waiting_orders(session)


async def remove_offline_riders_job(ctx) -> None:
    await remove_offline_riders()


def every(seconds: int) -> set[int]:
    """The seconds-of-the-minute at which a job runs every `seconds` seconds."""
    return set(range(0, 60, seconds))


class WorkerSettings:
    functions = [
        func(dispatch_order_job, name="dispatch_order"),
        func(expire_offer_job, name="expire_offer"),
    ]
    cron_jobs = [
        cron(
            redispatch_waiting_orders_job,
            name="redispatch_waiting_orders",
            second=every(settings.dispatch_retry_seconds),
        ),
        cron(remove_offline_riders_job, name="remove_offline_riders", second=every(5)),
    ]
    redis_settings = REDIS_SETTINGS
    # Results aren't needed, and not keeping them lets a job id be reused
    # as soon as the job has finished (see app/queue.py).
    keep_result = 0


async def stop_worker(worker: Worker) -> None:
    """Stops a worker started in-process with build_worker().

    Worker.close() can't be used on Windows: it relies on a Unix-only signal.
    This does the same: cancel running jobs and the main loop, then disconnect.
    """
    running = [*worker.tasks.values(), *([worker.main_task] if worker.main_task else [])]
    for task in running:
        task.cancel()
    await asyncio.gather(*running, return_exceptions=True)
    await worker.pool.aclose()


def build_worker(burst: bool = False) -> Worker:
    """A worker that can run inside another process (the API, or tests)."""
    return Worker(
        functions=WorkerSettings.functions,
        cron_jobs=WorkerSettings.cron_jobs,
        redis_settings=WorkerSettings.redis_settings,
        keep_result=WorkerSettings.keep_result,
        burst=burst,
        # Leave Ctrl+C / shutdown signals to the host process (uvicorn).
        handle_signals=False,
    )
