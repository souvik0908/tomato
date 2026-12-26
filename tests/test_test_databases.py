"""
Integration tests proving tests run on the separate test databases
(TEST_CASES.md I0.3, I0.4).
"""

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


async def test_app_uses_test_redis_database():  # I0.4
    expected = dotenv_values(".env")["TEST_REDIS_URL"].rsplit("/", 1)[-1]
    assert str(redis.connection_pool.connection_kwargs["db"]) == expected
