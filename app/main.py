"""
Tomato API entry point.

Creates the FastAPI app, registers the error handlers and routers.
Run locally with:  uv run uvicorn app.main:app --reload
OpenAPI docs are served at /docs.
"""

from fastapi import FastAPI
from sqlalchemy import text

from app.db import engine
from app.errors import error_response, register_error_handlers
from app.redis_client import redis

app = FastAPI(
    title="Tomato API",
    description="Food delivery backend: orders, dispatch, rider tracking, payments, AI support.",
    version="0.1.0",
)

register_error_handlers(app)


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
