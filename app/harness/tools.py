"""Typed tools: Pydantic in, Pydantic out, role-checked, errors as observations.

    @typed_tool("search_catalog", SearchArgs, ToolResult)
    async def search_catalog(args: SearchArgs, ctx: ToolContext) -> ToolResult: ...

What the decorator guarantees, whatever the model sends:

  * arguments are validated against `args_model` before the function runs; a
    bad call comes back to the model as a ToolMessage it can correct from,
    not as an exception that ends the turn
  * the caller's role is checked against `allowed_roles` (from the request's
    principal, not from anything the model said)
  * the return value is validated against `result_model`, so a tool cannot
    hand the model a shape the grounding middleware does not understand

The caller's identity rides a ContextVar set around the agent invocation
(`use_tool_context`). asyncio copies context into the tasks LangGraph spawns,
so every tool call in that turn sees it without threading it through args.
"""
from __future__ import annotations

import contextvars
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ValidationError

log = logging.getLogger("harness.tools")


@dataclass(frozen=True)
class ToolContext:
    user_id: int | None
    role: str = "user"
    conversation_id: int = 0


_ctx: contextvars.ContextVar[ToolContext | None] = contextvars.ContextVar("tool_ctx", default=None)


@contextmanager
def use_tool_context(ctx: ToolContext) -> Iterator[ToolContext]:
    token = _ctx.set(ctx)
    try:
        yield ctx
    finally:
        _ctx.reset(token)


def current_tool_context() -> ToolContext:
    return _ctx.get() or ToolContext(user_id=None, role="anonymous")


class ToolResult(BaseModel):
    """Default result: the text the model reads, plus the course ids it may cite."""
    text: str
    course_ids: list[int] = []


def _describe(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in exc.errors())


def typed_tool(name: str, args_model: type[BaseModel], result_model: type[BaseModel] = ToolResult,
               allowed_roles: tuple[str, ...] = ("user", "admin"),
               description: str | None = None):
    def decorate(fn: Callable[[BaseModel, ToolContext], Awaitable[BaseModel]]) -> StructuredTool:
        async def run(**kwargs) -> str:
            ctx = current_tool_context()
            if ctx.role not in allowed_roles:
                log.warning("tool %s refused for role %s", name, ctx.role)
                return f"Tool {name} is not permitted for this user."
            result = await fn(args_model(**kwargs), ctx)
            try:
                result = result_model.model_validate(result)
            except ValidationError as exc:
                log.error("tool %s returned an invalid result: %s", name, exc)
                return f"Tool {name} failed: it returned an invalid result."
            return getattr(result, "text", None) or result.model_dump_json()

        return StructuredTool.from_function(
            coroutine=run, name=name, args_schema=args_model,
            description=description or (fn.__doc__ or name).strip(),
            handle_validation_error=lambda exc: f"Invalid arguments for {name}: {_describe(exc)}",
        )
    return decorate
