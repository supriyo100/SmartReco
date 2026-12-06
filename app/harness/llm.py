"""The one entry point for non-agentic model calls: `complete()`.

Around every call it does the same seven things, so no call site can forget one:

    1. budget     refuse up front if the user is over today's tokens (Redis)
    2. prompt     the versioned system prompt; name@version goes on the trace
    3. providers  primary -> local; transient errors (429/5xx) back off and
                  retry the same provider, provider-level errors (401-404,
                  connection) trip its breaker and move on
    4. timeout    a hard per-attempt deadline (timeout_s)
    5. schema     with `response_model`, the reply must validate; on failure,
                  ONE repair turn quoting the validation error, then give up
    6. record     an OTel span and a Langfuse generation (each when configured),
                  token/cost metrics, an `llm_call_log` row per attempt, and
                  the budget charge
    7. degrade    NoProviderAvailable when nothing could serve the call — callers
                  catch it and use their deterministic template path

The chat agent's tool-calling loop goes through the same provider chain,
breaker and telemetry via LangChain middleware (app/agent/langchain_bridge.py)
plus the harness middleware (app/harness/guardrails.py, budget.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Literal

from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from app.agent import providers
from app.agent.retry import MAX_ATTEMPTS, RETRY_STATUS, next_delay
from app.agent.telemetry import record_llm_call
from app.auth.tokens import Principal
from app.config import settings
from app.harness.budget import check_and_charge
from app.harness.prompts import Prompt, get_prompt

log = logging.getLogger("harness.llm")
tracer = trace.get_tracer("smartreco.harness")


class NoProviderAvailable(RuntimeError):
    """No key configured, or every provider is down. Use the template path."""


class StructuredOutputError(ValueError):
    """The reply still failed validation after one repair turn."""


class ProviderRejectedJSON(RuntimeError):
    """The provider validated its own JSON-mode output and refused it (Groq:
    HTTP 400 `json_validate_failed`). A bad reply, not a provider outage, so it
    takes the repair path instead of tripping the breaker."""


def _is_json_rejection(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 400 and "json_validate_failed" in str(exc)


@dataclass
class LLMResult:
    text: str
    parsed: BaseModel | None
    usage: dict[str, int] = field(default_factory=dict)
    cost_usd: float = 0.0
    provider: str = ""
    model: str = ""


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    price_in, price_out = settings.MODEL_PRICES.get(model, (0.0, 0.0))
    return (prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000


def extract_json(raw: str) -> dict:
    """Tolerate fenced or prose-wrapped JSON: take the outermost {...}."""
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = txt.split("```", 2)[1]
        txt = txt[4:] if txt.lower().startswith("json") else txt
    start, end = txt.find("{"), txt.rfind("}")
    if start == -1 or end == -1:
        raise json.JSONDecodeError("no JSON object found", raw or "", 0)
    return json.loads(txt[start:end + 1])


async def _call(messages: list[dict], tier: str, *, kind: str, user_id: int | None,
                timeout_s: float, **kw):
    """One logical call across the provider chain. Returns (response, provider)."""
    chain = providers.chain(tier)
    if not chain:
        raise NoProviderAvailable("no LLM provider configured or available")
    last: Exception | None = None
    for name, client, model in chain:
        call_kw = dict(kw)
        if call_kw.get("max_tokens") is not None:          # reasoning models need headroom
            call_kw["max_tokens"] = max(int(call_kw["max_tokens"]), providers.REASONING_MIN_TOKENS)
        delay = 1.0
        for attempt in range(MAX_ATTEMPTS):
            t0 = time.perf_counter()
            try:
                resp = await asyncio.wait_for(
                    client.chat.completions.create(model=model, messages=messages, **call_kw),
                    timeout=timeout_s)
                providers.mark_up(name)
                providers.strip_reasoning(resp)
                u = getattr(resp, "usage", None)
                await record_llm_call(
                    kind=kind, provider=name, model=resp.model, user_id=user_id,
                    attempt=attempt + 1, is_fallback=name != chain[0][0],
                    prompt_tokens=getattr(u, "prompt_tokens", 0) or 0,
                    completion_tokens=getattr(u, "completion_tokens", 0) or 0,
                    total_tokens=getattr(u, "total_tokens", 0) or 0,
                    latency_ms=int((time.perf_counter() - t0) * 1000))
                return resp, name
            except Exception as exc:
                last = exc
                await record_llm_call(
                    kind=kind, provider=name, model=model, user_id=user_id,
                    attempt=attempt + 1, is_fallback=name != chain[0][0],
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    status="error", error=f"{type(exc).__name__}: {exc}")
                if _is_json_rejection(exc):
                    raise ProviderRejectedJSON(str(exc)) from exc
                if providers.is_provider_down(exc) or isinstance(exc, TimeoutError):
                    providers.mark_down(name, exc)
                    break
                status = getattr(exc, "status_code", None)
                if attempt == MAX_ATTEMPTS - 1 or (status is not None and status not in RETRY_STATUS):
                    break
                await asyncio.sleep(next_delay(delay, exc))
                delay *= 2
        log.warning("provider %s could not serve %s (%s)", name, kind,
                    type(last).__name__ if last else "?")
    raise NoProviderAvailable(f"all providers failed: {last!r}") from last


async def complete(*, kind: str, messages: list[dict],
                   model_tier: Literal["fast", "writer"],
                   principal: Principal | None, prompt: Prompt | None,
                   response_model: type[BaseModel] | None = None,
                   timeout_s: float = 20, temperature: float | None = None,
                   max_tokens: int | None = None) -> LLMResult:
    user_id = principal.user_id if principal else None
    await check_and_charge(user_id, 0)                    # raises BudgetExceeded

    msgs = list(messages)
    if prompt is not None and not any(m.get("role") == "system" for m in msgs):
        msgs.insert(0, {"role": "system", "content": prompt.render()})
    kw: dict = {}
    if temperature is not None:
        kw["temperature"] = temperature
    if max_tokens is not None:
        kw["max_tokens"] = max_tokens
    schema = ""
    if response_model is not None:
        schema = json.dumps(response_model.model_json_schema())
        msgs.append({"role": "system",
                     "content": f"Reply with only a JSON object matching this schema:\n{schema}"})
        kw["response_format"] = {"type": "json_object"}

    from app.observability import llm_generation, record_llm_usage

    with (
        tracer.start_as_current_span(f"llm.{kind}") as span,
        llm_generation(f"llm.{kind}", model=model_tier, input=msgs,
                       version=prompt.ref if prompt else None) as generation,
    ):
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("smartreco.llm.kind", kind)
        span.set_attribute("smartreco.llm.tier", model_tier)
        if prompt is not None:
            span.set_attribute("smartreco.prompt", prompt.ref)

        totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        parsed: BaseModel | None = None
        resp = provider = None
        for turn in range(2 if response_model is not None else 1):
            try:
                resp, provider = await _call(msgs, model_tier, kind=kind, user_id=user_id,
                                             timeout_s=timeout_s, **kw)
            except ProviderRejectedJSON as exc:
                if turn == 1:
                    raise StructuredOutputError(f"{kind}: provider rejected JSON twice") from exc
                log.info("%s: provider rejected its JSON-mode reply; repair turn without it", kind)
                # Let the model answer as text; our own validator judges it.
                kw.pop("response_format", None)
                msgs = [*msgs, {"role": "user", "content": get_prompt("json_repair").render(
                    error="the previous reply was not valid JSON", schema=schema)}]
                continue
            u = getattr(resp, "usage", None)
            for k in totals:
                totals[k] += getattr(u, k, 0) or 0
            text = resp.choices[0].message.content or ""
            if response_model is None:
                break
            try:
                parsed = response_model.model_validate(extract_json(text))
                break
            except (ValidationError, json.JSONDecodeError) as exc:
                if turn == 1:
                    raise StructuredOutputError(f"{kind}: invalid after repair: {exc}") from exc
                log.info("%s: reply failed validation, one repair turn", kind)
                msgs = [*msgs, {"role": "assistant", "content": text},
                        {"role": "user", "content": get_prompt("json_repair").render(
                            error=str(exc)[:500], schema=schema)}]

        model = getattr(resp, "model", "")
        cost = cost_usd(model, totals["prompt_tokens"], totals["completion_tokens"])
        span.set_attribute("gen_ai.system", provider or "")
        span.set_attribute("gen_ai.response.model", model)
        span.set_attribute("gen_ai.usage.input_tokens", totals["prompt_tokens"])
        span.set_attribute("gen_ai.usage.output_tokens", totals["completion_tokens"])
        span.set_attribute("smartreco.llm.cost_usd", cost)
        generation.update(model=model, output=text,
                          usage_details={"input": totals["prompt_tokens"],
                                         "output": totals["completion_tokens"]},
                          cost_details={"total": cost},
                          metadata={"provider": provider, "kind": kind})
    record_llm_usage(provider=provider or "", model=model, kind=kind,
                     tokens=totals["total_tokens"], cost_usd=cost)

    await check_and_charge(user_id, totals["total_tokens"])
    return LLMResult(text=text, parsed=parsed, usage=totals, cost_usd=cost,
                     provider=provider or "", model=model)


async def list_models() -> list[str]:
    """Model ids the primary provider serves (admin model picker). [] on failure."""
    import httpx

    if not settings.PRIMARY_API_KEY:
        return []
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            resp = await http.get(f"{settings.PRIMARY_BASE_URL.rstrip('/')}/models",
                                  headers={"Authorization": f"Bearer {settings.PRIMARY_API_KEY}"})
            resp.raise_for_status()
            payload = resp.json()
        rows = payload.get("data", []) if isinstance(payload, dict) else payload
        return sorted({r.get("id") for r in rows if isinstance(r, dict) and r.get("id")})
    except Exception as exc:
        log.warning("could not list primary models: %s", exc)
        return []


async def check_models_at_startup() -> None:
    """Log whether the configured models are actually served. Never raises."""
    ids = set(await list_models())
    if not ids:
        return
    for m in (settings.MODEL_FAST, settings.MODEL_WRITER):
        if m in ids:
            log.info("model %s: available", m)
        else:
            log.warning("model %s: NOT LISTED by the primary provider — verify", m)
