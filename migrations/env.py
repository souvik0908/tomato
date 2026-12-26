"""
Alembic migration runner.

Uses the same DATABASE_URL as the app (from app.config), so there is only
one place to configure the database.

Common commands:
    uv run alembic revision --autogenerate -m "add orders table"
    uv run alembic upgrade head
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

# Import every models module so its tables are registered on Base.metadata.
# Add a line here when a new module gets tables.
import app.auth.models  # noqa: F401
import app.dispatch.models  # noqa: F401
import app.menu.models  # noqa: F401
import app.orders.models  # noqa: F401
import app.payments.models  # noqa: F401
from app.config import settings
from app.db import Base

config = context.config
if config.config_file_name is not None:
    # disable_existing_loggers=False: when migrations run inside the app's process
    # (e.g. the test setup), keep the app's own loggers working.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Autogenerate compares the database against these table definitions.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade --sql)."""
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(settings.database_url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
