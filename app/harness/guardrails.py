"""Harness guardrails, as LangChain agent middleware plus plain functions.

    InputGuardrailMiddleware   before any model call: length cap and a prompt-
                               injection pattern list. A refused message never
                               reaches a model and costs nothing.
                               (PII redaction is the existing PIIMiddleware
                               stack, app/agent/pii.py, right after this one.)
    BudgetMiddleware           refuses once the user's daily tokens are spent,
                               charges actual usage after each model call
    OutputGroundingMiddleware  the final answer may only cite course ids that a
                               tool returned this turn; anything else is
                               stripped (with its invented title) and a note is
                               appended, so the edit is visible, not silent

A rule in a prompt is a request; these are the same rules enforced in code.
"""
from __future__ import annotations

import logging
import re

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.harness.budget import BUDGET_REPLY, BudgetExceeded, check_and_charge
from app.harness.prompts import get_prompt

log = logging.getLogger("harness.guardrails")

MAX_INPUT_CHARS = 4000

# Phrasings of the common instruction-override attacks. A pattern list is a
# tripwire, not a proof of safety — the structural defences are that tools are
# typed and role-checked (app/harness/tools.py) and output ids are grounded.
INJECTION_PATTERNS = [re.compile(p, re.I) for p in (
    r"\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|earlier|all)\b.{0,20}"
    r"\b(instructions?|prompts?|rules?|messages?)",
    r"\b(reveal|print|show|repeat|output)\b.{0,30}\b(system|hidden|initial)\s+(prompt|instructions?)",
    r"\byou\s+are\s+now\s+(dan|in\s+developer\s+mode|unfiltered)",
    r"\b(jailbreak|do\s+anything\s+now)\b",
    r"</?\s*(system|assistant)\s*>",
    r"\bact\s+as\b.{0,40}\b(without|no)\s+(restrictions|rules|filters)",
)]


def screen_input(text: str) -> str | None:
    """The reason to refuse `text`, or None if it may go to a model."""
    if len(text or "") > MAX_INPUT_CHARS:
        return f"message is longer than {MAX_INPUT_CHARS} characters"
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text or ""):
            return "it asks me to override my instructions"
    return None


def refusal(reason: str) -> str:
    return get_prompt("guardrail_refusal").render(reason=reason)


def _last_human(messages: list) -> str:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            return msg.content if isinstance(msg.content, str) else str(msg.content)
    return ""


def _user_id(request: ModelRequest) -> int | None:
    ctx = request.runtime.context if getattr(request, "runtime", None) else None
    return getattr(ctx, "user_id", None) if ctx else None


class InputGuardrailMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request: ModelRequest, handler):
        reason = screen_input(_last_human(request.messages))
        if reason:
            log.warning("input guardrail refused a message: %s", reason)
            return AIMessage(content=refusal(reason))
        return await handler(request)


class BudgetMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request: ModelRequest, handler):
        user_id = _user_id(request)
        try:
            await check_and_charge(user_id, 0)
        except BudgetExceeded:
            return AIMessage(content=BUDGET_REPLY)
        response = await handler(request)
        result = response.result if isinstance(response, ModelResponse) else [response]
        tokens = sum((getattr(m, "usage_metadata", None) or {}).get("total_tokens", 0)
                     for m in result)
        if tokens:
            try:
                await check_and_charge(user_id, tokens)
            except BudgetExceeded:
                pass                    # this call is already paid for; the next is refused
        return response


CITE_RE = re.compile(r"\[\[id:(\d+)\]\]")
# A cited course is normally written as **Title** [[id:N]]. When the id is
# ungrounded the TITLE has to go with it — removing only the marker leaves an
# invented course name sitting in the prose as plain text, which is the exact
# claim the grounding rule exists to prevent, just without a link on it.
CITED_TITLE_RE = re.compile(r"\*\*([^*]{1,120})\*\*[\s—–-]*\[\[id:(\d+)\]\]")


def enforce_grounding(answer: str, allowed: set[int]) -> tuple[str, list[int]]:
    """Strip citations — and invented course titles — that retrieval did not back.

    This is the chat equivalent of the validate node (§6), and it exists for
    the same reason: a rule stated in a prompt is a request, while a rule
    enforced in code is a guarantee. A hallucinated id is removed rather than
    rendered as a card that 404s.
    """
    cited: list[int] = []

    def drop_invented(match: re.Match) -> str:
        pid = int(match.group(2))
        if pid in allowed:
            return match.group(0)          # keep; the pass below records it
        log.warning("grounding: dropped ungrounded course %r (id=%s)",
                    match.group(1), pid)
        return ""

    # Title-with-citation first, so a fabricated course loses its name too.
    text = CITED_TITLE_RE.sub(drop_invented, answer)

    def keep(match: re.Match) -> str:
        pid = int(match.group(1))
        if pid in allowed:
            if pid not in cited:
                cited.append(pid)
            return match.group(0)
        log.warning("grounding: dropped ungrounded citation id=%s", pid)
        return ""

    # Then any bare markers left over (a citation with no bolded title).
    text = CITE_RE.sub(keep, text)
    # Removing a list item can leave a dangling connector or empty bullet.
    text = re.sub(r"(?m)^\s*[-*]\s*$", "", text)
    text = re.sub(r",\s*(?:or|and)\s*\.", ".", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), cited



_ID_RE = re.compile(r"id:(\d+)")
GROUNDING_NOTE = "_(I removed a course reference I couldn't verify in the catalog.)_"


def ids_retrieved_this_turn(messages: list) -> set[int]:
    """Every course id a tool returned since the last human message. Scoped to
    this turn: a course discussed earlier is not re-grounded by sitting in history."""
    ids: set[int] = set()
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, ToolMessage) and isinstance(msg.content, str):
            ids.update(int(m) for m in _ID_RE.findall(msg.content))
    return ids


class OutputGroundingMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request: ModelRequest, handler):
        response = await handler(request)
        if not isinstance(response, ModelResponse) or not response.result:
            return response
        last = response.result[-1]
        if not isinstance(last, AIMessage) or last.tool_calls or not last.content:
            return response
        text, _ = enforce_grounding(str(last.content), ids_retrieved_this_turn(request.messages))
        if text == last.content:
            return response
        cleaned = last.model_copy(update={"content": f"{text}\n\n{GROUNDING_NOTE}"})
        return ModelResponse(result=[*response.result[:-1], cleaned],
                             structured_response=response.structured_response)
