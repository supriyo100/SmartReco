"""The data layer: an explicitly sized pool, one session per request that
commits or rolls back as a unit, and the Postgres-only columns hybrid search
is built on (a generated tsvector and a pgvector column)."""
import pytest
from sqlalchemy import func, select, text

from app.config import settings
from app.db.models import User
from app.db.session import engine, get_db, make_engine, session_scope


async def test_pool_is_configured():
    """The production engine: explicit pool sizing, pre-ping on."""
    e = make_engine(settings.DATABASE_URL)
    try:
        assert e.dialect.name == "postgresql"
        assert e.pool.size() == 10
        assert e.pool._max_overflow == 20
        assert e.pool._pre_ping is True
        assert e.pool._recycle == 1800
    finally:
        await e.dispose()


async def test_test_engine_uses_null_pool():
    """Under test the app runs in TestClient's thread loop *and* pytest's
    loop; a pooled async connection must never cross between them."""
    from sqlalchemy.pool import NullPool
    assert isinstance(engine.pool, NullPool)


async def test_get_db_commits_on_success():
    gen = get_db()
    s = await anext(gen)
    s.add(User(email="ok@x.io", password_hash="x", role="user"))
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    async with session_scope() as s2:
        n = await s2.scalar(select(func.count()).where(User.email == "ok@x.io"))
    assert n == 1


async def test_get_db_rolls_back_on_error():
    gen = get_db()
    s = await anext(gen)
    s.add(User(email="rb@x.io", password_hash="x", role="user"))
    await s.flush()
    with pytest.raises(RuntimeError):
        await gen.athrow(RuntimeError("boom"))
    async with session_scope() as s2:
        n = await s2.scalar(select(func.count()).where(User.email == "rb@x.io"))
    assert n == 0


async def test_tsvector_and_vector_columns_exist():
    async with session_scope() as s:
        tsv = await s.scalar(text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_name='products' AND column_name='search_tsv'"))
        vec = await s.scalar(text(
            "SELECT udt_name FROM information_schema.columns "
            "WHERE table_name='chunks' AND column_name='embedding'"))
    assert tsv == "tsvector"
    assert vec == "vector"


async def test_pending_approvals_table_exists():
    async with session_scope() as s:
        n = await s.scalar(text(
            "SELECT count(*) FROM information_schema.tables WHERE table_name='pending_approvals'"))
    assert n == 1
