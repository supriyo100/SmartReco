"""Human approval for actions with outside effects.

An automated job never performs such an action directly. It `enqueue`s a
`PendingApproval` carrying everything needed to perform it later; an admin
approves or rejects it at /admin/approvals; `decide` runs the registered
executor for that kind exactly once.

Exactly once: `decide` locks the row (SELECT ... FOR UPDATE) and only acts on a
row still `pending`. Two admins clicking at once, a double-submit, or a retry
all serialize on the lock, and every caller after the first sees the decision
already made and returns it unchanged.

Executors re-check their own preconditions at execution time. A re-engagement
mail approved on Thursday for a user who came back on Wednesday is skipped,
not sent — the approval authorises the action, it does not freeze the world.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.tokens import Principal
from app.db.models import PendingApproval

log = logging.getLogger("approvals")

# An executor performs the approved action. It returns (status, detail):
# status is "sent" | "skipped" | "failed".
Executor = Callable[[dict], Awaitable[tuple[str, str]]]
_executors: dict[str, Executor] = {}


def register_executor(kind: str, fn: Executor) -> None:
    _executors[kind] = fn


async def enqueue(db: AsyncSession, kind: str, payload: dict) -> PendingApproval:
    row = PendingApproval(kind=kind, payload=payload, status="pending")
    db.add(row)
    await db.flush()
    log.info("approval #%s queued: %s %s", row.id, kind, payload)
    return row


async def has_pending(db: AsyncSession, kind: str, key: str, value) -> bool:
    """Whether a pending approval of `kind` already targets payload[key] == value."""
    return bool(await db.scalar(
        select(PendingApproval.id).where(PendingApproval.kind == kind,
                                         PendingApproval.status == "pending",
                                         PendingApproval.payload[key].astext == str(value))
        .limit(1)))


async def decide(db: AsyncSession, approval_id: int, approver: Principal,
                 approve: bool) -> PendingApproval:
    row = await db.scalar(select(PendingApproval).where(PendingApproval.id == approval_id)
                          .with_for_update())
    if row is None:
        raise LookupError(f"no approval #{approval_id}")
    if row.status != "pending":
        return row                                   # already decided: idempotent

    row.decided_by, row.decided_at = approver.user_id, datetime.utcnow()
    if not approve:
        row.status = "rejected"
    elif (executor := _executors.get(row.kind)) is None:
        row.status, row.error = "failed", f"no executor registered for {row.kind!r}"
    else:
        try:
            row.status, row.error = await executor(row.payload)
        except Exception as exc:                     # recorded on the row, not raised
            log.exception("approval #%s executor failed", row.id)
            row.status, row.error = "failed", f"{type(exc).__name__}: {exc}"[:500]
    await db.flush()
    log.info("approval #%s %s by user %s (%s)", row.id, row.status, approver.user_id, row.error)
    return row


async def _send_reengage(payload: dict) -> tuple[str, str]:
    from app.mail.messages import send_reengage

    result = await send_reengage(int(payload["user_id"]))
    if result.mode == "skipped":
        return "skipped", result.detail
    return ("sent", result.mode) if result.ok else ("failed", result.detail)


register_executor("reengage_email", _send_reengage)
