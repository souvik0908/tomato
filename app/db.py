"""
Database connection (PostgreSQL via SQLAlchemy async).

- `engine` holds the connection pool.
- `SessionLocal` creates a session (one unit of work / transaction).
- `get_session` is a FastAPI dependency that gives each request its own session.
  Use it in routes as `session: SessionDep`.
- `Base` is the parent class for all table models.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

engine = create_async_engine(settings.database_url, pool_pre_ping=True)

# expire_on_commit=False lets us keep reading an object's fields after commit.
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
