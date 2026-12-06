"""Request-scoped sessions: handlers receive their session from Depends(get_db),
so a request is one unit of work and a test can substitute the session."""
import pathlib
import re

from fastapi.testclient import TestClient

from app.db.session import async_session, get_db
from app.main import app


def test_route_session_is_overridable():
    used = []

    async def tracked_db():
        async with async_session() as s:
            used.append(s)
            yield s

    app.dependency_overrides[get_db] = tracked_db
    try:
        with TestClient(app) as client:
            r = client.get("/")
        assert r.status_code == 200
        assert len(used) == 1
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_no_handler_opens_its_own_session():
    """Only app/db/session.py may call async_session() directly."""
    offenders = []
    for path in pathlib.Path("app").rglob("*.py"):
        if path.as_posix() == "app/db/session.py":
            continue
        if re.search(r"\basync_session\(\)", path.read_text(encoding="utf-8")):
            offenders.append(path.as_posix())
    assert offenders == []


def test_keyword_search_uses_postgres_full_text(db):
    """/search runs on the tsvector column (the SQLite FTS5 table is gone)."""
    import asyncio

    from app.db.models import Product
    from app.db.session import session_scope

    async def seed():
        async with session_scope() as s:
            s.add(Product(title="Kubernetes for Platform Engineers", slug="k8s-pe",
                          description="Operate clusters", category="cloud", level="intermediate",
                          price=10.0, tags=["kubernetes"]))
    asyncio.run(seed())
    with TestClient(app) as client:
        r = client.get("/search", params={"q": "kubernetes clusters"})
    assert r.status_code == 200
    assert "Kubernetes for Platform Engineers" in r.text
