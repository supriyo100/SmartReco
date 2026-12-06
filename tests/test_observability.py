"""Observability is optional and must never be able to break a request:
no endpoint -> no exporter; unreachable endpoint -> requests still succeed."""
from __future__ import annotations

import logging

from opentelemetry.sdk.trace import TracerProvider

from app import observability as obs
from tests._http import http_client


async def test_metrics_endpoint_exposes_llm_tokens():
    obs.record_llm_usage(provider="primary", model="m-test", kind="unit",
                         tokens=42, cost_usd=0.001)
    async with http_client() as c:
        r = await c.get("/metrics")
    assert r.status_code == 200
    assert 'llm_tokens_total{kind="unit",model="m-test",provider="primary"} 42.0' in r.text
    assert "http_request_duration_seconds" in r.text
    assert "rerank_latency_seconds" in r.text


async def test_request_latency_is_labelled_by_route_template():
    async with http_client() as c:
        await c.get("/healthz")
        r = await c.get("/metrics")
    assert 'route="/healthz"' in r.text


def test_tracing_noop_without_endpoint(monkeypatch):
    monkeypatch.setattr(obs.settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "")
    assert obs.build_tracer_provider() is None


async def test_requests_succeed_when_exporter_unreachable(monkeypatch, caplog):
    """An app instrumented with a provider whose collector is down: same status
    codes, spans really are exported (and fail), and the failure is only logged."""
    from httpx import ASGITransport, AsyncClient
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    from fastapi import FastAPI

    monkeypatch.setattr(obs.settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    provider = obs.build_tracer_provider()
    assert isinstance(provider, TracerProvider)
    exported: list[int] = []
    exporter = provider._active_span_processor._span_processors[0].span_exporter
    real_export = exporter.export
    monkeypatch.setattr(exporter, "export",
                        lambda spans: (exported.append(len(spans)), real_export(spans))[1])

    app = FastAPI()

    @app.get("/ok")
    async def ok():
        return {"ok": True}

    @app.get("/missing")
    async def missing():
        from fastapi import HTTPException
        raise HTTPException(404)

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            assert (await c.get("/ok")).status_code == 200
            assert (await c.get("/missing")).status_code == 404
        with caplog.at_level(logging.WARNING):
            provider.force_flush(timeout_millis=5000)
    finally:
        provider.shutdown()
        FastAPIInstrumentor.uninstrument_app(app)
    assert sum(exported) >= 2                                # spans reached the exporter
    assert any("export" in r.getMessage().lower() or "transient" in r.getMessage().lower()
               for r in caplog.records)                      # and the failure was logged


def test_langfuse_unreachable_never_raises(monkeypatch):
    """Keys set, host down: an LLM generation still opens, records and flushes."""
    monkeypatch.setattr(obs.settings, "LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setattr(obs.settings, "LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(obs.settings, "LANGFUSE_HOST", "http://127.0.0.1:9")
    monkeypatch.setattr(obs, "_langfuse", None)
    client = obs.langfuse_client()
    assert client is not None
    with obs.llm_generation("llm.test", model="m", input=[{"role": "user", "content": "hi"}],
                            version="p@v1") as gen:
        gen.update(output="ok", usage_details={"input": 1, "output": 1})
    client.flush()
    client.shutdown()


def test_trace_id_in_log_record(caplog):
    obs.install_log_trace_ids()
    tracer = TracerProvider().get_tracer("test")
    with caplog.at_level(logging.INFO):
        with tracer.start_as_current_span("work") as span:
            logging.getLogger("x").info("inside a span")
        want = format(span.get_span_context().trace_id, "032x")
        assert caplog.records[-1].trace_id == want
        logging.getLogger("x").info("outside")
        assert caplog.records[-1].trace_id == "-"


def test_langfuse_disabled_without_keys(monkeypatch):
    monkeypatch.setattr(obs.settings, "LANGFUSE_PUBLIC_KEY", "")
    assert obs.langfuse_client() is None
    with obs.llm_generation("llm.test", model="m", input=[]) as gen:
        gen.update(output="ok")                        # no-op, no error


def test_langfuse_only_exports_llm_spans():
    class _Scope:
        def __init__(self, name):
            self.name = name

    class _Span:
        def __init__(self, scope):
            self.instrumentation_scope = _Scope(scope)

    assert obs.export_to_langfuse(_Span("smartreco.harness")) is True
    assert obs.export_to_langfuse(_Span("langfuse-sdk")) is True
    assert obs.export_to_langfuse(_Span("opentelemetry.instrumentation.fastapi")) is False
    assert obs.export_to_langfuse(_Span("opentelemetry.instrumentation.sqlalchemy")) is False
