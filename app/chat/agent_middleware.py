"""Chat-agent-specific middleware: the per-turn system prompt and the offline
degradation path. The generic guardrails (input screen, budget, output
grounding) live in the harness: app/harness/guardrails.py.
"""
from __future__ import annotations

import logging

from langchain.agents.middleware import dynamic_prompt, wrap_model_call
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

log = logging.getLogger("chat.agent_middleware")

@dynamic_prompt
def chat_system_prompt(request: ModelRequest) -> str:
    """The per-turn system prompt: the fixed advisor rules plus the
    profile/resume/history knowledge block built for this specific turn.

    `create_agent`'s `system_prompt=` is a single fixed string set once at
    import time — too early for anything user-specific. `ChatContext.knowledge`
    (set per invocation in `answer()`) is what makes this dynamic instead.
    """
    from app.chat.agent import SYSTEM_PROMPT

    ctx = request.runtime.context if request.runtime else None
    knowledge = getattr(ctx, "knowledge", "") if ctx else ""
    return f"{SYSTEM_PROMPT}\n\n{knowledge}" if knowledge else SYSTEM_PROMPT


def _parse_course_lines(text: str) -> list[dict]:
    """Parse `_fmt_course()`-shaped tool output back into plain dicts.

    `_fmt_course` (app/chat/agent.py) is the one place course-formatting
    logic lives; this is its inverse, used only by the offline fallback below
    to build a bullet list without a second round trip to the database.
    """
    out = []
    for line in (text or "").splitlines():
        bits = dict(b.split(":", 1) for b in line.split(" | ") if ":" in b)
        if "id" not in bits:
            continue
        title = line.split(" | ")[0].split("id:" + bits["id"] + " ", 1)[-1].strip()
        out.append({"id": int(bits["id"]), "title": title or f"course {bits['id']}",
                    "category": bits.get("category", ""), "level": bits.get("level", ""),
                    "price": bits.get("price", "")})
    return out


@wrap_model_call(name="OfflineReplyMiddleware")
async def offline_reply(request: ModelRequest, handler):
    """Outermost fallback: if every model provider is exhausted (see
    `app/agent/langchain_bridge.py:provider_fallback_middleware`), answer from
    whatever `search_catalog` already found this turn instead of failing the
    request. Visibly a fallback, same as the pre-agent `_offline_reply()` —
    it never pretends to be the model.
    """
    try:
        return await handler(request)
    except Exception as exc:
        log.warning("chat agent: all model providers failed (%s); offline reply", exc)

    courses = []
    seen = set()
    for msg in reversed(request.messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, ToolMessage) and isinstance(msg.content, str):
            for row in _parse_course_lines(msg.content):
                if row["id"] not in seen:
                    seen.add(row["id"])
                    courses.append(row)

    if not courses:
        text = ("I can't reach the recommendation model right now, and I "
                "don't have any matching courses from this conversation yet. "
                "Try naming a specific skill — 'RAG', 'LangGraph', 'MLOps' — "
                "and I'll take another look.")
    else:
        lines = ["I'm running without the language model right now, so here "
                "is a direct catalog match rather than tailored advice:"]
        for c in courses[:3]:
            price = c["price"] or "—"
            lines.append(f"- **{c['title']}** [[id:{c['id']}]] — "
                         f"{c['category']}, {c['level']}, {price}")
        text = "\n".join(lines)

    return AIMessage(content=text)
