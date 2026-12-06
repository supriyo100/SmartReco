"""LangGraph checkpoints in Postgres (AsyncPostgresSaver over a psycopg pool).

The chat agent pauses for human approval before writing to a learner's
profile; the paused run is a checkpoint. Kept in the application database, a
pause survives a restart and can be resumed by any replica — the SQLite file it
replaced could do neither.

The pool is separate from SQLAlchemy's: LangGraph speaks psycopg directly and
needs autocommit connections with dict rows. It is small (checkpoint writes are
one row per graph step) and opened in the app lifespan.
"""
from __future__ import annotations

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import settings

_saver: AsyncPostgresSaver | None = None


def _conninfo(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


async def open_checkpointer(url: str | None = None, max_size: int = 5) -> AsyncPostgresSaver:
    """Open a pool and a saver on it; creates the checkpoint tables if missing."""
    pool = AsyncConnectionPool(
        conninfo=_conninfo(url or settings.DATABASE_URL), min_size=1, max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False)
    await pool.open()
    saver = AsyncPostgresSaver(pool)
    await saver.setup()
    return saver


async def close_checkpointer(saver: AsyncPostgresSaver) -> None:
    await saver.conn.close()


async def get_checkpointer() -> AsyncPostgresSaver:
    """The process-wide saver; opened by the lifespan, or lazily on first use."""
    global _saver
    if _saver is None:
        _saver = await open_checkpointer()
    return _saver


async def shutdown() -> None:
    global _saver
    if _saver is not None:
        await close_checkpointer(_saver)
        _saver = None
