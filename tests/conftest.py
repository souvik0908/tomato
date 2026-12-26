"""
Shared test fixtures.

Tests run against their OWN databases, completely separate from the main ones:
  - Postgres: TEST_DATABASE_URL  (e.g. the `tomato_test` database)
  - Redis:    TEST_REDIS_URL     (e.g. Redis database number 1)

How it works: before the app is imported, we overwrite DATABASE_URL and
REDIS_URL in the process environment with the test values. Environment
variables take priority over .env, so the app only ever sees the test
databases. If the test and main settings are the same, we stop immediately
rather than risk wiping real data.

Integration tests use real Postgres and Redis (from docker-compose), because
things like row locks and Redis GEO can't be faked reliably.
"""

import asyncio
import os

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy.engine import make_url


def switch_to_test_databases() -> None:
    # Real environment variables win over the .env file (same rule as the app).
    env = {**dotenv_values(".env"), **os.environ}

    for name in ("TEST_DATABASE_URL", "TEST_REDIS_URL"):
        if not env.get(name):
            raise RuntimeError(f"{name} is not set. Add it to .env (see .env.example).")

    if env["TEST_DATABASE_URL"] == env.get("DATABASE_URL"):
        raise RuntimeError("TEST_DATABASE_URL must be different from DATABASE_URL.")
    if env["TEST_REDIS_URL"] == env.get("REDIS_URL"):
        raise RuntimeError("TEST_REDIS_URL must be different from REDIS_URL.")

    os.environ["DATABASE_URL"] = env["TEST_DATABASE_URL"]
    os.environ["REDIS_URL"] = env["TEST_REDIS_URL"]


# Must run before anything imports app.config.
switch_to_test_databases()

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.redis_client import redis  # noqa: E402


async def create_test_database_if_missing() -> None:
    """Create the test Postgres database (e.g. `tomato_test`) on first run."""
    url = make_url(settings.database_url)
    # Connect to the default `postgres` database to be able to create another one.
    conn = await asyncpg.connect(
        user=url.username, password=url.password, host=url.host, port=url.port,
        database="postgres",
    )
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def prepare_test_databases():
    """Once per test run: create the test DB, migrate it to the latest schema."""
    asyncio.run(create_test_database_if_missing())
    # Alembic reads DATABASE_URL from app.config, which now points at the test DB.
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(scope="session", autouse=True)
async def clean_test_redis(prepare_test_databases):
    """Start every test run with an empty test Redis database."""
    await redis.flushdb()
    yield


@pytest.fixture
async def client():
    """HTTP client that calls the app in-process (no server needed)."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
