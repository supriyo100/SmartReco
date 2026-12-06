"""Tools the chat agent (app/chat/agent.py) can call.

Every tool is a `typed_tool` (app/harness/tools.py): Pydantic-validated
arguments and result, role-checked, with validation errors returned to the
model as an observation. The caller's identity comes from the harness
ToolContext set around the agent invocation — never from model-supplied args.

`search_catalog` and `get_course_details` format results with
`app/chat/agent.py:_fmt_course()` — the same `id:N | Title | ...` shape the
old single-shot prompt used — so the grounding and offline-fallback
middleware (app/chat/agent_middleware.py) can parse course ids out of tool
output with one shared regex instead of each surface inventing its own.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import settings
from app.db.models import Product, UserProfile
from app.db.session import session_scope
from app.harness.tools import ToolContext, ToolResult, typed_tool
from app.rag import retrieve

log = logging.getLogger("chat.tools")

RETRIEVE_K = 6


@dataclass
class ChatContext:
    """Runtime context for one chat turn — the per-request identity that
    would otherwise need a closure over every tool.

    `knowledge` is the profile/resume/history-derived system-prompt block
    `app/chat/agent.py:build_user_context()` already assembles per turn;
    carried here so the dynamic-prompt middleware (agent_middleware.py) can
    read it without a second DB round trip.
    """
    user_id: int
    knowledge: str = ""
    conversation_id: int = 0


class SearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=200, description="What to search for.")
    max_price: float | None = Field(None, ge=0, description="Price ceiling in rupees.")
    level: Literal["beginner", "intermediate", "advanced"] | None = None


class CourseArgs(BaseModel):
    course_id: int = Field(gt=0)


class ProfileUpdateArgs(BaseModel):
    target_role: str | None = Field(None, max_length=120)
    budget_max: float | None = Field(None, ge=0)
    weekly_hours: int | None = Field(None, ge=0, le=80)
    current_role: str | None = Field(None, max_length=120)


class RefreshArgs(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


@typed_tool("search_catalog", SearchArgs, ToolResult)
async def search_catalog(args: SearchArgs, ctx: ToolContext) -> ToolResult:
    """Search the course catalog. Returns up to 6 matching courses.

    Call this when the learner asks about a topic, skill or role and you do
    not already have matching courses from earlier in this turn. `max_price`
    filters to courses at or below that price (in rupees). `level` narrows to
    'beginner', 'intermediate' or 'advanced' when the learner has said which
    they want.
    """
    from app.chat.agent import _fmt_course

    courses, _path = await retrieve(args.query, top_k=RETRIEVE_K, max_price=args.max_price,
                                    rerank_query=args.query, level=args.level)
    if not courses:
        return ToolResult(text="No courses matched that search.")
    return ToolResult(text="\n".join(_fmt_course(p) for p in courses),
                      course_ids=[p.id for p in courses])


@typed_tool("get_course_details", CourseArgs, ToolResult)
async def get_course_details(args: CourseArgs, ctx: ToolContext) -> ToolResult:
    """Get full details for one course by id, when you need more than the
    search result gave you — e.g. the learner asks what a course actually
    covers before you recommend it."""
    from app.chat.agent import _fmt_course

    async with session_scope() as s:
        product = (await s.execute(
            select(Product).where(Product.id == args.course_id, Product.is_active.is_(True))
        )).scalar_one_or_none()
    if product is None:
        return ToolResult(text=f"No active course with id {args.course_id}.")
    return ToolResult(text=_fmt_course(product), course_ids=[product.id])


@typed_tool("update_learner_profile", ProfileUpdateArgs, ToolResult)
async def update_learner_profile(args: ProfileUpdateArgs, ctx: ToolContext) -> ToolResult:
    """Save a profile fact the learner just stated in conversation — their
    target role, budget ceiling, weekly hours available, or current role.
    Only pass the field(s) they actually stated; leave the rest unset. This
    pauses for the learner's confirmation before it takes effect."""
    fields = args.model_dump(exclude_none=True)
    if not fields or ctx.user_id is None:
        return ToolResult(text="Nothing to update.")

    async with session_scope() as s:
        profile = (await s.execute(
            select(UserProfile).where(UserProfile.user_id == ctx.user_id)
        )).scalar_one_or_none()
        if profile is None:
            profile = UserProfile(user_id=ctx.user_id)
            s.add(profile)
        for k, v in fields.items():
            setattr(profile, k, v)
        await s.commit()

    return ToolResult(text=f"Updated: {', '.join(f'{k}={v}' for k, v in fields.items())}.")


@typed_tool("refresh_recommendations", RefreshArgs, ToolResult)
async def refresh_recommendations(args: RefreshArgs, ctx: ToolContext) -> ToolResult:
    """Trigger a recommendation refresh when the conversation revealed a
    durable preference (a new target role, budget, or goal) the stored
    recommendation set does not account for yet. `reason` is a short phrase
    for why (e.g. 'target role changed to ML Engineer')."""
    from app.agent.graph import maybe_generate

    if settings.ENV == "test" or ctx.user_id is None:
        return ToolResult(text="Skipped.")
    report = await maybe_generate(ctx.user_id, reason_hint=args.reason)
    if not report.get("ran"):
        return ToolResult(text=f"Not refreshed ({report.get('reason', 'no_trigger')}).")
    if not report.get("stored"):
        return ToolResult(text="Refresh ran but produced nothing new.")
    return ToolResult(text=f"Recommendations refreshed: {report.get('items', 0)} items.")


CHAT_TOOLS = [search_catalog, get_course_details, update_learner_profile,
             refresh_recommendations]
