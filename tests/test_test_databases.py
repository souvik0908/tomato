"""
Integration tests for the test setup: tests run on the separate test databases,
and app logging still works after migrations (TEST_CASES.md I0.3 to I0.5).
"""

import logging

from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.db import engine
from app.redis_client import redis


async def test_app_uses_test_postgres_database():  # I0.3
    expected = make_url(dotenv_values(".env")["TEST_DATABASE_URL"]).database
    async with engine.connect() as conn:
        current = await conn.scalar(text("SELECT current_database()"))
    assert current == expected


def test_app_loggers_stay_enabled_after_migrations():  # I0.5
    # The test setup runs Alembic migrations, which configure logging.
    # That must not switch off the app's own loggers.
    assert logging.getLogger("app.errors").disabled is False


async def test_app_uses_test_redis_database():  # I0.4
    expected = dotenv_values(".env")["TEST_REDIS_URL"].rsplit("/", 1)[-1]
    assert str(redis.connection_pool.connection_kwargs["db"]) == expected
