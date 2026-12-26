"""
Tomato API entry point.

Creates the FastAPI app, registers the error handlers and routers.
Run locally with:  uv run uvicorn app.main:app --reload --port 8010
OpenAPI docs are served at /docs.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.auth.router import router as auth_router
from app.auth.service import ensure_admin_exists
from app.db import SessionLocal, engine
from app.errors import error_response, register_error_handlers
from app.eval.router import router as eval_router
from app.menu.router import router as menu_router
from app.orders.router import router as orders_router
from app.payments.router import router as payments_router
from app.redis_client import redis
from app.riders.router import router as riders_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once when the server starts.
    async with SessionLocal() as session:
        await ensure_admin_exists(session)
    yield


app = FastAPI(
    title="Tomato API",
    description="Food delivery backend: orders, dispatch, rider tracking, payments, AI support.",
    version="0.1.0",
    lifespan=lifespan,
)

register_error_handlers(app)
app.include_router(auth_router)
app.include_router(orders_router)
app.include_router(menu_router)
app.include_router(riders_router)
app.include_router(payments_router)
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
