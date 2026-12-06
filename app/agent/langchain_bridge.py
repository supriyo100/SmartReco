"""Bridge between the provider chain (app/agent/providers.py) and the chat
agent's LangChain middleware stack (app/chat/agent.py).

`provider_fallback_middleware` reuses `providers.chain()` for provider
selection and the circuit breaker, and delegates the model call itself to
`handler(request.override(model=...))`: `ChatOpenAI` already does the
message/tool-call translation the agent loop needs, and it raises the openai
SDK's exceptions, whose `.status_code` `providers.is_provider_down()` reads.
Same retry/breaker/telemetry policy as the non-agentic path in
app/harness/llm.py.
"""
from __future__ import annotations

import asyncio
import logging
import time

from langchain.agents.middleware import wrap_model_call
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI

from app.config import settings

log = logging.getLogger("agent.langchain_bridge")


def build_chat_models() -> dict[str, ChatOpenAI]:
    """One `ChatOpenAI` per provider tier, keyed like `providers.chain()`.

    Reasoning models (gpt-oss, Qwen3) spend completion tokens on hidden
    reasoning before visible content, hence the REASONING_MIN_TOKENS floor.
    """
    from app.agent.providers import REASONING_MIN_TOKENS

    return {
        "primary": ChatOpenAI(base_url=settings.PRIMARY_BASE_URL,
                              api_key=settings.PRIMARY_API_KEY or "none",
                              model=settings.MODEL_WRITER,
                              temperature=0.6, max_tokens=REASONING_MIN_TOKENS),
        "local": ChatOpenAI(base_url=settings.OLLAMA_BASE_URL, api_key="ollama",
                            model=settings.OLLAMA_MODEL_WRITER,
                            temperature=0.6, max_tokens=REASONING_MIN_TOKENS),
    }


def _strip_think(response: ModelResponse) -> ModelResponse:
    """Apply providers.strip_think_text() to the AIMessage LangChain returned.

    Same rule as the OpenAI-SDK path (providers.strip_reasoning), now applied
    to a LangChain `AIMessage` instead of a raw `ChatCompletion` — doubly
    relevant with Ollama serving Qwen models directly.
    """
    from app.agent.providers import strip_think_text

    cleaned_result = []
    for msg in response.result:
        if isinstance(msg, AIMessage) and isinstance(msg.content, str) and msg.content:
            cleaned = strip_think_text(msg.content)
            if cleaned != msg.content:
                msg = msg.model_copy(update={"content": cleaned})
        cleaned_result.append(msg)
    if cleaned_result == response.result:
        return response
    return ModelResponse(result=cleaned_result,
                         structured_response=response.structured_response)


@wrap_model_call
async def provider_fallback_middleware(request: ModelRequest, handler):
    """Provider fallback + retry for the agent's model calls.

    Tries each provider `providers.chain()` returns, in order (primary, then
    local Ollama when enabled). Within a provider: up to 3 attempts with
    exponential backoff on a transient status (429/5xx). Across providers: a
    provider-level failure (401/402/403/404, or a connection/timeout error)
    trips the circuit breaker and moves on immediately, no retry.

    Raises the last error once every provider/attempt is exhausted — caught
    by `OfflineReplyMiddleware` (app/chat/agent_middleware.py), which is
    outside this middleware in the stack and degrades instead of 500ing.
    """
    from app.agent.providers import chain, is_provider_down, mark_down, mark_up
    from app.agent.retry import MAX_ATTEMPTS, RETRY_STATUS, next_delay
    from app.agent.telemetry import record_llm_call

    ctx = request.runtime.context if request.runtime else None
    user_id = getattr(ctx, "user_id", None) if ctx else None
    conversation_id = getattr(ctx, "conversation_id", None) or None if ctx else None

    models = build_chat_models()
    providers = chain("writer")
    if not providers:
        raise RuntimeError("no LLM provider available (no key, or all in cooldown)")

    last_error: Exception | None = None
    for name, _client, model_name in providers:
        chat_model = models.get(name)
        if chat_model is None:
            continue
        delay = 1.0
        for attempt in range(MAX_ATTEMPTS):
            t0 = time.perf_counter()
            try:
                response = await handler(request.override(model=chat_model))
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                mark_up(name)
                response = _strip_think(response)
                usage = _usage_from_result(response.result)
                from app.harness.llm import cost_usd
                from app.observability import record_llm_usage

                record_llm_usage(provider=name, model=model_name, kind="chat", tokens=usage[2],
                                 cost_usd=cost_usd(model_name, usage[0], usage[1]))
                await record_llm_call(
                    kind="chat", provider=name, model=model_name, user_id=user_id,
                    conversation_id=conversation_id, attempt=attempt + 1,
                    is_fallback=(name != providers[0][0]),
                    prompt_tokens=usage[0], completion_tokens=usage[1],
                    total_tokens=usage[2], latency_ms=elapsed_ms)
                return response
            except Exception as e:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                last_error = e
                await record_llm_call(
                    kind="chat", provider=name, model=model_name, user_id=user_id,
                    conversation_id=conversation_id, attempt=attempt + 1,
                    is_fallback=(name != providers[0][0]),
                    latency_ms=elapsed_ms, status="error",
                    error=f"{type(e).__name__}: {e}")
                if is_provider_down(e):
                    mark_down(name, e)
                    break                       # next provider, no retries
                status = getattr(e, "status_code", None)
                if attempt == MAX_ATTEMPTS - 1 or (status is not None and status not in RETRY_STATUS):
                    break                       # give this provider up
                await asyncio.sleep(next_delay(delay, e))
                delay *= 2
        log.warning("provider %s could not serve the chat agent call (%s)", name,
                    type(last_error).__name__ if last_error else "?")

    raise last_error or RuntimeError("all providers failed")


def _usage_from_result(result: list) -> tuple[int, int, int]:
    """(prompt, completion, total) tokens from the AIMessage LangChain
    returned, or zeros if the provider didn't report usage."""
    for msg in reversed(result):
        meta = getattr(msg, "usage_metadata", None)
        if meta:
            return (meta.get("input_tokens", 0) or 0,
                    meta.get("output_tokens", 0) or 0,
                    meta.get("total_tokens", 0) or 0)
    return (0, 0, 0)
