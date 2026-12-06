"""Alembic runs async against the same engine settings as the app.

`include_object` keeps LangGraph's checkpoint tables out of autogenerate:
AsyncPostgresSaver.setup() owns those, and a migration that tried to drop
them would delete every paused chat conversation.
"""
import asyncio
import logging.config

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.db import session as _session  # noqa: F401  (Windows selector loop policy)
from app.db.models import Base

if context.config.config_file_name:
    logging.config.fileConfig(context.config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "table" and name and name.startswith("checkpoint"))


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata,
                      include_object=include_object, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    url = context.config.attributes.get("url") or settings.DATABASE_URL
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        await conn.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=settings.DATABASE_URL, target_metadata=target_metadata,
                      literal_binds=True, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_run_async())
