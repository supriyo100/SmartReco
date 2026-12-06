"""Shared database bootstrap for evaluation scripts and the test suite.

Evaluations write users, events and profiles, so — exactly like the tests —
they run against a database whose name ends in `_test` and never against the
development database. `configure()` must run before any `app.*` import, since
importing app.db.session is what binds the engine.
"""
from __future__ import annotations

import os

DEFAULT_URL = "postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco_test"


def configure(env_var: str = "EVAL_DATABASE_URL") -> str:
    url = os.environ.get(env_var) or os.environ.get("TEST_DATABASE_URL") or DEFAULT_URL
    db = url.rsplit("/", 1)[-1].split("?", 1)[0]
    if not db.endswith("_test"):
        raise SystemExit(f"{env_var} must name a database ending in '_test', got {url!r}")
    os.environ.setdefault("ENV", "test")
    os.environ.setdefault("SCHEDULER_ENABLED", "false")
    os.environ["DATABASE_URL"] = url
    return url


def reset_schema(url: str) -> None:
    """Drop everything and rebuild through the real migrations."""
    import psycopg
    from alembic.config import Config

    from alembic import command

    sync_url = url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(sync_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")
