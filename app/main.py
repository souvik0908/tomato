"""
Tomato API entry point.

Creates the FastAPI app, registers the error handlers, rate limiting and routers.
Run locally with:  uv run uvicorn app.main:app --reload --port 8010
OpenAPI docs are served at /docs.
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.auth.router import router as auth_router
from app.auth.service import ensure_admin_exists
from app.config import settings
from app.db import SessionLocal, engine
from app.dispatch.router import router as dispatch_router
from app.errors import error_response, register_error_handlers
from app.eval.demo_accounts import ensure_demo_accounts
from app.eval.router import router as eval_router
from app.menu.router import router as menu_router
from app.orders.router import router as orders_router
from app.payments.router import router as payments_router
from app.queue import close_queue
from app.rate_limit import RateLimitMiddleware
from app.redis_client import redis
from app.riders.router import router as riders_router
from app.support.router import router as support_router
from app.tracking.router import router as tracking_router
from app.worker import build_worker, stop_worker


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once when the server starts.
    async with SessionLocal() as session:
        await ensure_admin_exists(session)
        if settings.demo_accounts_enabled:
            await ensure_demo_accounts(session)

    # Optionally run the queue worker in this process (one service instead of two).
    # It still runs jobs in the background, never inside a request.
    worker = build_worker() if settings.run_worker_in_api else None
    worker_task = asyncio.create_task(worker.async_run()) if worker else None

    yield

    # Runs once when the server stops.
    if worker:
        await stop_worker(worker)
        worker_task.cancel()
    await close_queue()


app = FastAPI(
    title="Tomato API",
    description="Food delivery backend: orders, dispatch, rider tracking, payments, AI support.",
    version="0.1.0",
    lifespan=lifespan,
)

register_error_handlers(app)
app.add_middleware(RateLimitMiddleware)
app.include_router(auth_router)
app.include_router(orders_router)
app.include_router(tracking_router)
app.include_router(menu_router)
app.include_router(riders_router)
app.include_router(dispatch_router)
app.include_router(payments_router)
app.include_router(support_router)
app.include_router(eval_router)


@app.get(
    "/health",
    tags=["system"],
    summary="Health check",
    description=(
        "Checks that the API can reach Postgres and Redis. Public, no auth. "
        "Used by Render's health check."
    ),
    responses={
        200: {
            "description": "Everything is reachable",
            "content": {
                "application/json": {
                    "example": {"status": "ok", "database": "ok", "redis": "ok"}
                }
            },
        },
        503: {
            "description": "A dependency is down (error code `SERVICE_UNAVAILABLE`)",
            "content": {
                "application/json": {
                    "example": {
                        "error": {
                            "code": "SERVICE_UNAVAILABLE",
                            "message": "A dependency is down",
                            "details": {"database": "ok", "redis": "down"},
                        }
                    }
                }
            },
        },
    },
)
async def health():
    checks = {}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "down"

    try:
        await redis.ping()
        checks["redis"] = "ok"
    except Exception:
        checks["redis"] = "down"

    if "down" in checks.values():
        return error_response(503, "SERVICE_UNAVAILABLE", "A dependency is down", checks)
    return {"status": "ok", **checks}
