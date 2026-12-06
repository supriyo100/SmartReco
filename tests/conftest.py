import os

os.environ.setdefault("ENV", "test")
os.environ.setdefault("SCHEDULER_ENABLED", "false")

# The test database is a SEPARATE DATABASE, always, and its name must end in
# `_test`. This must be set before app.config or app.db.session is imported.
#
# Learned the hard way (SQLite era): without it, DATABASE_URL pointed at the
# real development database and a suite run left 36 "Test Course" products in
# the dev catalog, visible on the browse page and in digest emails. Tests must
# never be able to touch dev data.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco_test",
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

# Mail must take the store-to-disk path under test, so no test run can reach a
# real SMTP server even with working credentials in a developer's .env.
os.environ["SMTP_HOST"] = ""
os.environ["SMTP_USER"] = ""
os.environ["SMTP_PASS"] = ""
# Observability off unless a test turns it on explicitly.
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = ""
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402


def _db_name(url: str) -> str:
    return url.rsplit("/", 1)[-1].split("?", 1)[0]


def pytest_sessionstart(session):
    """Start each run from an empty schema, built by the real migrations.

    Running `alembic upgrade head` (not `create_all`) means every test run also
    proves the migrations produce the schema the models describe.
    """
    if not _db_name(TEST_DATABASE_URL).endswith("_test"):
        raise pytest.UsageError(
            f"TEST_DATABASE_URL must name a database ending in '_test', got {TEST_DATABASE_URL!r}")

    import psycopg

    from evals._db import reset_schema

    try:
        reset_schema(TEST_DATABASE_URL)
    except psycopg.OperationalError as exc:
        raise pytest.UsageError(
            f"cannot reach the test database ({exc}). Start it with `make infra`.") from exc


@pytest.fixture(scope="session", autouse=True)
def _guard_database_url():
    """Fail loudly if anything re-pointed the engine at a non-test database."""
    from app.db.session import engine

    assert _db_name(str(engine.url)).endswith("_test"), (
        f"tests are pointed at {engine.url!r} — refusing to run against a non-test "
        "database. Check that conftest.py is imported before app.config."
    )
    yield


_TRUNCATE_SQL: str | None = None


@pytest_asyncio.fixture(autouse=True)
async def db():
    """Every test starts from empty tables (schema kept, identities reset)."""
    global _TRUNCATE_SQL
    from sqlalchemy import text

    from app.db.models import Base
    from app.db.session import engine

    if _TRUNCATE_SQL is None:
        names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        _TRUNCATE_SQL = f"TRUNCATE {names} RESTART IDENTITY CASCADE"
    async with engine.begin() as conn:
        await conn.execute(text(_TRUNCATE_SQL))
    yield


@pytest.fixture(autouse=True)
def redis(monkeypatch):
    """An in-memory Redis for every test (fakeredis), patched into app.cache."""
    import fakeredis.aioredis

    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        import app.cache as cache
    except ImportError:          # app.cache arrives with the auth task
        yield fake
        return
    monkeypatch.setattr(cache, "_client", fake, raising=False)
    yield fake


@pytest.fixture
def broken_redis(monkeypatch):
    """Call it to make every Redis call fail the way a dead server does."""
    import redis.exceptions

    import app.cache as cache

    class _Down:
        def __getattr__(self, name):
            def _fail(*_a, **_k):
                raise redis.exceptions.ConnectionError("redis is down")
            return _fail

    def _break():
        monkeypatch.setattr(cache, "_client", _Down())
    return _break
