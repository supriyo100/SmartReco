"""Database engine, connection pool and session lifecycles.

Two ways to get a session, one rule each:

* `get_db` — a FastAPI dependency. One `AsyncSession` per request, committed
  when the handler returns, rolled back if it raises. Handlers never open their
  own sessions, which is what makes a request a unit of work and lets tests
  swap the session with `app.dependency_overrides[get_db]`.
* `session_scope()` — the same commit/rollback semantics for code with no
  request: scheduler jobs, CLIs, the event batch writer, telemetry.

The pool is sized explicitly (settings.DB_POOL_*) rather than left to library
defaults: `pool_size` steady connections, `max_overflow` burst on top,
`pool_timeout` before a request gives up waiting, `pool_recycle` below typical
server/load-balancer idle timeouts, and `pool_pre_ping` so a connection killed
while idle is replaced instead of failing the request that drew it.
"""
from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.config import settings


def use_psycopg_compatible_loop() -> None:
    """psycopg's async driver cannot run on Windows' default Proactor loop.
    Linux (the container) is unaffected. CLIs call this before asyncio.run();
    importing this module also applies it, for the app and the tests."""
    if sys.platform == "win32":  # pragma: no cover
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


use_psycopg_compatible_loop()



def make_engine(url: str, *, null_pool: bool = False) -> AsyncEngine:
    """The app's engine. `null_pool` is for the test suite only: tests drive
    the app from two event loops (pytest's and TestClient's thread), and a
    pooled async connection opened on one loop cannot be used on another."""
    if null_pool:
        return create_async_engine(url, poolclass=NullPool)
    return create_async_engine(
        url,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT,
        pool_recycle=settings.DB_POOL_RECYCLE,
        pool_pre_ping=True,
    )


engine = make_engine(settings.DATABASE_URL, null_pool=settings.ENV == "test")

async_session = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, committed or rolled back."""
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """`get_db` semantics for code that is not handling a request."""
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
