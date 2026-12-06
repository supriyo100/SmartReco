"""Human approval for outbound email: the weekly re-engagement sweep proposes,
an admin disposes. Nothing leaves the building without a decision, and a
decision is applied exactly once however many times it is submitted."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.auth.tokens import Principal
from app.db.models import Event, PendingApproval, Product, User
from app.db.session import session_scope
from app.mail import sender
from tests._http import http_client

ADMIN = Principal(user_id=1, role="admin", jti="t")


@pytest.fixture
def outbox(tmp_path, monkeypatch):
    monkeypatch.setattr(sender, "MAIL_DIR", tmp_path)
    return tmp_path


async def _idle_user() -> int:
    async with session_scope() as s:
        user = User(email=f"idle-{uuid.uuid4().hex[:8]}@example.com", password_hash="x",
                    is_active=True, digest_opt_in=True)
        product = Product(title="Vector Databases", slug=f"vdb-{uuid.uuid4().hex[:6]}",
                          category="GenAI", level="intermediate", price=1000, rating=4.5,
                          description="pgvector and friends", tags=["vector"])
        s.add_all([user, product])
        await s.flush()
        s.add(Event(event_uuid=uuid.uuid4().hex, user_id=user.id, session_id="s",
                    event_type="product_view", product_id=product.id,
                    ts=datetime.utcnow() - timedelta(days=30)))
        return user.id


async def _pending() -> list[PendingApproval]:
    async with session_scope() as s:
        return list((await s.execute(select(PendingApproval))).scalars().all())


async def test_reengage_enqueues_not_sends(outbox):
    from app.mail.digest import run_reengage

    uid = await _idle_user()
    report = await run_reengage()
    assert list(outbox.glob("*.eml")) == []
    rows = await _pending()
    assert [(r.kind, r.status, r.payload["user_id"]) for r in rows] == [
        ("reengage_email", "pending", uid)]
    assert report["queued"] == 1

    await run_reengage()                       # a second sweep does not duplicate
    assert len(await _pending()) == 1


async def test_approve_sends_once(outbox):
    from app.approvals.service import decide
    from app.mail.digest import run_reengage

    await _idle_user()
    await run_reengage()
    (row,) = await _pending()

    async def approve():
        async with session_scope() as s:
            return await decide(s, row.id, ADMIN, approve=True)

    first, second = await asyncio.gather(approve(), approve())
    assert {first.status, second.status} == {"sent"}
    assert len(list(outbox.glob("*.eml"))) == 1
    async with session_scope() as s:
        assert await decide(s, row.id, ADMIN, approve=True)
    assert len(list(outbox.glob("*.eml"))) == 1


async def test_reject_never_sends(outbox):
    from app.approvals.service import decide
    from app.mail.digest import run_reengage

    await _idle_user()
    await run_reengage()
    (row,) = await _pending()
    async with session_scope() as s:
        out = await decide(s, row.id, ADMIN, approve=False)
    assert out.status == "rejected" and out.decided_by == ADMIN.user_id
    async with session_scope() as s:
        again = await decide(s, row.id, ADMIN, approve=True)   # a decision is final
    assert again.status == "rejected"
    assert list(outbox.glob("*.eml")) == []


async def test_unknown_kind_fails_visibly():
    from app.approvals.service import decide, enqueue

    async with session_scope() as s:
        row = await enqueue(s, "launch_rockets", {"n": 1})
    async with session_scope() as s:
        out = await decide(s, row.id, ADMIN, approve=True)
    assert out.status == "failed" and "no executor" in out.error


async def test_non_admin_cannot_approve():
    async with http_client() as c:
        await c.post("/auth/register", data={"email": f"u-{uuid.uuid4().hex[:8]}@example.com",
                                             "password": "hunter2hunter2"})
        assert (await c.get("/admin/approvals")).status_code == 403
        assert (await c.post("/admin/approvals/1/approve")).status_code == 403


async def test_admin_approves_over_http(outbox):
    from app.mail.digest import run_reengage

    await _idle_user()
    await run_reengage()
    (row,) = await _pending()
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    async with http_client() as c:
        await c.post("/auth/register", data={"email": email, "password": "hunter2hunter2"})
        async with session_scope() as s:
            await s.execute(update(User).where(User.email == email).values(role="admin"))
        # Role lives in the JWT: log in again to pick up the promotion.
        await c.post("/auth/login", data={"email": email, "password": "hunter2hunter2"})
        page = await c.get("/admin/approvals")
        assert page.status_code == 200 and "reengage_email" in page.text
        r = await c.post(f"/admin/approvals/{row.id}/approve")
        assert r.status_code == 303
    (after,) = await _pending()
    assert after.status == "sent", (after.status, after.error)
    # The admin's own registration also wrote a welcome mail; count the nudge.
    bodies = [p.read_bytes().decode("utf-8", "replace") for p in outbox.glob("*.eml")]
    assert sum("Vector Databases" in b for b in bodies) == 1
