"""Which provider serves a call, and what happens when one stops working.

Two tiers, one rule: **primary first, local on a provider-level failure, and
never on a prompt-level one.**

    primary   any OpenAI-compatible endpoint (PRIMARY_BASE_URL + PRIMARY_API_KEY)
    local     an Ollama daemon (OLLAMA_ENABLED), no key, no per-call cost

That distinction is the whole design. A 401/402/403/404 or a refused
connection means *this provider cannot serve any request right now* — retrying
it is pointless and switching is correct. A malformed-JSON response or a schema
violation is about the prompt; re-sending it to a different model spends money
to fail twice (app/harness/llm.py repairs those in place instead).

A circuit breaker keeps a dead provider from being retried on every call: once
a provider returns a provider-level error it is skipped for OUTAGE_COOLDOWN_S,
and the first success after that clears it.
"""
from __future__ import annotations

import logging
import re
import time

from openai import AsyncOpenAI

from app.config import settings

log = logging.getLogger("providers")

# Status codes that mean "this provider is unusable", not "this request was
# bad". 429 is deliberately NOT here — it is transient and the caller backs
# off and retries, which is the right response to rate limiting.
PROVIDER_DOWN_STATUS = {401, 402, 403, 404}

# Long enough that a dead key does not cost a round trip per call; short enough
# that topping up an account takes effect without a restart.
OUTAGE_COOLDOWN_S = 300

_clients: dict[str, AsyncOpenAI] = {}
# provider name -> unix time when it may be tried again
_down_until: dict[str, float] = {}


def primary_client() -> AsyncOpenAI:
    if "primary" not in _clients:
        _clients["primary"] = AsyncOpenAI(base_url=settings.PRIMARY_BASE_URL,
                                          api_key=settings.PRIMARY_API_KEY or "none")
    return _clients["primary"]


def local_client() -> AsyncOpenAI:
    """Ollama, OpenAI-wire-compatible. No key — Ollama does not ask for one."""
    if "local" not in _clients:
        _clients["local"] = AsyncOpenAI(base_url=settings.OLLAMA_BASE_URL, api_key="ollama")
    return _clients["local"]


def reset_clients() -> None:
    """Drop cached clients and cooldowns — after the admin saves a new key, so
    the next call uses it instead of the client built from the old one."""
    _clients.clear()
    _down_until.clear()


def is_provider_down(error: Exception) -> bool:
    """True when the error says the PROVIDER is unusable, not the prompt."""
    status = getattr(error, "status_code", None)
    if status in PROVIDER_DOWN_STATUS:
        return True
    # Connection-level failures are provider-level by definition: nothing
    # about a different prompt would fix a refused connection.
    return type(error).__name__ in ("APIConnectionError", "APITimeoutError",
                                    "InternalServerError")


def mark_down(provider: str, error: Exception | None = None) -> None:
    _down_until[provider] = time.time() + OUTAGE_COOLDOWN_S
    log.warning("provider %s marked down for %ds (%s)", provider, OUTAGE_COOLDOWN_S,
                f"{type(error).__name__}: {str(error)[:120]}" if error else "")


def mark_up(provider: str) -> None:
    if _down_until.pop(provider, None) is not None:
        log.info("provider %s recovered", provider)


def available(provider: str) -> bool:
    return time.time() >= _down_until.get(provider, 0.0)


def reset_breakers() -> None:
    """Test hook. Module-level state would otherwise leak between tests."""
    _down_until.clear()


def chain(tier: str) -> list[tuple[str, AsyncOpenAI, str]]:
    """(provider, client, model) to try in order for a "fast" or "writer" call.

    Providers without a key, disabled, or inside a cooldown are left out, so an
    empty list means there is nothing to try and the caller must degrade.
    ENV=test always returns [] — the suite never reaches a real model.
    """
    writer = tier == "writer"
    out: list[tuple[str, AsyncOpenAI, str]] = []
    if settings.ENV == "test":
        return out
    if settings.PRIMARY_API_KEY and available("primary"):
        out.append(("primary", primary_client(),
                    settings.MODEL_WRITER if writer else settings.MODEL_FAST))
    if settings.OLLAMA_ENABLED and available("local"):
        out.append(("local", local_client(),
                    settings.OLLAMA_MODEL_WRITER if writer else settings.OLLAMA_MODEL_FAST))
    return out


# Reasoning models emit hidden chain-of-thought before any visible content, so
# a max_tokens sized for the answer alone truncates them to an empty string
# with finish_reason="length". Measured: gpt-oss-120b spends ~45 completion
# tokens reasoning about "reply with: ok"; qwen3.6-27b spends ~170. This floor
# covers the reasoning, and non-reasoning models are unaffected because they
# stop at their natural end well before it.
REASONING_MIN_TOKENS = 1200

# Some models return their chain-of-thought inside `content`, wrapped in
# <think> tags, rather than in a separate `reasoning` field. Qwen3 does this.
# Rendering that verbatim in a chat bubble shows the user the model talking to
# itself about them, which is worse than a bad answer.
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S | re.I)
# An unterminated block — the response was cut off mid-thought — leaves an
# opening tag with no close. Everything from it onward is reasoning.
# `<think` not `<think>`: a truncation can land inside the opening tag itself.
_THINK_OPEN_RE = re.compile(r"<think.*", re.S | re.I)


def strip_think_text(content: str, *, model: str = "?") -> str:
    """Remove <think> blocks from a raw content string. The text-level half of
    `strip_reasoning()`, split out so a non-OpenAI-SDK response shape (a
    LangChain `AIMessage`, for the chat agent's model-fallback middleware —
    see app/agent/langchain_bridge.py) can reuse the same rule instead of a
    second regex living in a second file.

    A response that is only reasoning (truncated mid-thought, nothing visible
    ever produced) cleans to empty — there is no answer to keep, so callers
    see the same empty content the raw response effectively had.
    """
    if not content or "<think" not in content.lower():
        return content

    # Closed blocks first, then any unterminated tag left over. Both passes
    # always run: a response can contain a complete <think>…</think> AND a
    # second one truncated by max_tokens, and stopping after the first pass
    # would ship that remainder to the user.
    cleaned = _THINK_OPEN_RE.sub("", _THINK_RE.sub("", content)).strip()
    if not cleaned:
        log.warning("model %s returned only reasoning, no answer", model)
    return cleaned


def strip_reasoning(response) -> None:
    """Remove <think> blocks from a chat completion, in place.

    Done here rather than at each call site because every consumer has the
    same requirement, and one that forgets ships raw chain-of-thought to a user.
    """
    for choice in getattr(response, "choices", []) or []:
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        if not content:
            continue
        message.content = strip_think_text(content, model=getattr(response, "model", "?"))


def any_chat_provider() -> bool:
    """Whether a chat call could be served at all.

    Call sites that have a deterministic fallback ask this first, so a keyless
    deployment never pays for a failed request.
    """
    return bool(chain("fast"))
