"""Tracing, LLM observability and metrics — all optional, none able to break a request.

    traces   OpenTelemetry SDK -> OTLP/HTTP -> otel-collector -> Jaeger (:16686)
             FastAPI, SQLAlchemy, httpx and Redis are auto-instrumented; the
             harness adds an `llm.<kind>` span per model call.
             Installed only when OTEL_EXPORTER_OTLP_ENDPOINT is set.
    LLM      Langfuse (self-hosted, :3000) on the SAME tracer provider, with a
             filter so only LLM/agent/tool spans reach it — not every SQL query.
             Enabled only when both LANGFUSE keys are set.
    metrics  Prometheus text at GET /metrics: request latency by route
             template, LLM tokens and cost, budget rejections, re-rank latency.
    logs     every record carries `trace_id` (32 hex, or "-"), so a log line
             can be pasted into Jaeger's search.

Exporters run in background threads with batching: a dead collector costs a
log line, never a failed request (tests/test_observability.py pins that).
"""
from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Iterator

from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from app.config import settings

log = logging.getLogger("observability")

# ---- metrics -------------------------------------------------------------------
REQUEST_LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency",
                            ["route", "method", "status"])
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens used", ["provider", "model", "kind"])
LLM_COST_USD = Counter("llm_cost_usd_total", "Estimated LLM spend (USD)",
                       ["provider", "model", "kind"])
BUDGET_REJECTIONS = Counter("budget_rejections_total", "Requests refused by the token budget")
RERANK_LATENCY = Histogram("rerank_latency_seconds", "Second-stage re-rank latency", ["mode"],
                           buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2.5))


def record_llm_usage(*, provider: str, model: str, kind: str, tokens: int,
                     cost_usd: float = 0.0) -> None:
    LLM_TOKENS.labels(provider=provider, model=model, kind=kind).inc(tokens)
    if cost_usd:
        LLM_COST_USD.labels(provider=provider, model=model, kind=kind).inc(cost_usd)


# ---- logs ----------------------------------------------------------------------
_factory_installed = False


def install_log_trace_ids() -> None:
    """Add `trace_id` to every LogRecord (a record factory, so it reaches every
    handler, including ones added later)."""
    global _factory_installed
    if _factory_installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = base(*args, **kwargs)
        ctx = trace.get_current_span().get_span_context()
        record.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else "-"
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True


def configure_logging() -> None:
    install_log_trace_ids()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s [trace=%(trace_id)s] %(message)s")


# ---- traces --------------------------------------------------------------------
def export_to_langfuse(span) -> bool:
    """Langfuse gets LLM, agent and tool spans; framework spans stay in Jaeger."""
    scope = getattr(getattr(span, "instrumentation_scope", None), "name", "") or ""
    return not scope.startswith("opentelemetry.instrumentation")


def build_tracer_provider():
    """A TracerProvider with the OTLP exporter, or None when tracing is off."""
    endpoint = settings.OTEL_EXPORTER_OTLP_ENDPOINT.rstrip("/")
    if not endpoint:
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create(
        {"service.name": settings.OTEL_SERVICE_NAME, "deployment.environment": settings.ENV}))
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", timeout=2)))
    return provider


_langfuse = None


def langfuse_client():
    """The Langfuse client, or None unless both keys are configured."""
    global _langfuse
    if not (settings.LANGFUSE_PUBLIC_KEY and settings.LANGFUSE_SECRET_KEY):
        return None
    if _langfuse is None:
        from langfuse import Langfuse

        provider = trace.get_tracer_provider()
        _langfuse = Langfuse(
            public_key=settings.LANGFUSE_PUBLIC_KEY, secret_key=settings.LANGFUSE_SECRET_KEY,
            host=settings.LANGFUSE_HOST, environment=settings.ENV,
            should_export_span=export_to_langfuse,
            tracer_provider=provider if hasattr(provider, "add_span_processor") else None)
    return _langfuse


class _NoGeneration:
    def update(self, **_kw) -> None:
        pass


@contextlib.contextmanager
def llm_generation(name: str, *, model: str, input, version: str | None = None) -> Iterator:
    """A Langfuse generation around one model call; a no-op when disabled."""
    lf = langfuse_client()
    if lf is None:
        yield _NoGeneration()
        return
    with lf.start_as_current_observation(as_type="generation", name=name, model=model,
                                         input=input, version=version) as gen:
        yield gen


def langchain_callbacks() -> list:
    """Langfuse's LangChain handler for the chat agent (agent + tool spans)."""
    if langfuse_client() is None:
        return []
    from langfuse.langchain import CallbackHandler

    return [CallbackHandler()]


# ---- wiring --------------------------------------------------------------------
def setup_observability(app) -> None:
    """Called once from app.main: metrics always, tracing/Langfuse when configured."""
    configure_logging()

    @app.middleware("http")
    async def _latency(request, call_next):
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            REQUEST_LATENCY.labels(route=getattr(route, "path", "unmatched"),
                                   method=request.method, status=str(status)
                                   ).observe(time.perf_counter() - start)

    from fastapi.responses import Response

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    provider = build_tracer_provider()
    if provider is not None:
        trace.set_tracer_provider(provider)
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.redis import RedisInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        from app.db.session import engine

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,health,metrics,static")
        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
        HTTPXClientInstrumentor().instrument()
        RedisInstrumentor().instrument()
        log.info("tracing on: OTLP -> %s", settings.OTEL_EXPORTER_OTLP_ENDPOINT)
    if langfuse_client() is not None:
        log.info("langfuse on: %s", settings.LANGFUSE_HOST)


def shutdown_observability() -> None:
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()
    if _langfuse is not None:
        _langfuse.flush()
