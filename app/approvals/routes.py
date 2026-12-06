"""Admin review of pending actions. Router-level require_role("admin")."""
from __future__ import annotations

from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.service import decide
from app.auth.deps import require_role
from app.auth.tokens import Principal
from app.db.models import PendingApproval
from app.db.session import get_db
from app.web.templating import render
from fastapi import APIRouter, Depends, HTTPException, Request

router = APIRouter(prefix="/admin/approvals", tags=["admin"],
                   dependencies=[Depends(require_role("admin"))])


@router.get("")
async def list_approvals(request: Request, db: AsyncSession = Depends(get_db)):
    pending = (await db.execute(select(PendingApproval).where(PendingApproval.status == "pending")
                                .order_by(PendingApproval.created_at))).scalars().all()
    decided = (await db.execute(select(PendingApproval).where(PendingApproval.status != "pending")
                                .order_by(PendingApproval.decided_at.desc()).limit(50))).scalars().all()
    return render(request, "admin/approvals.html", pending=pending, decided=decided)


async def _decide(approval_id: int, approve: bool, db: AsyncSession, admin: Principal):
    try:
        await decide(db, approval_id, admin, approve)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return RedirectResponse("/admin/approvals", status_code=303)


@router.post("/{approval_id}/approve")
async def approve(approval_id: int, db: AsyncSession = Depends(get_db),
                  admin: Principal = Depends(require_role("admin"))):
    return await _decide(approval_id, True, db, admin)


@router.post("/{approval_id}/reject")
async def reject(approval_id: int, db: AsyncSession = Depends(get_db),
                 admin: Principal = Depends(require_role("admin"))):
    return await _decide(approval_id, False, db, admin)
