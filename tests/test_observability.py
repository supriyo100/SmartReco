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


async def test_requests_succeed_when_exporter_unreachable(monkeypatch):
    monkeypatch.setattr(obs.settings, "OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    provider = obs.build_tracer_provider()
    assert isinstance(provider, TracerProvider)
    tracer = provider.get_tracer("test")
    try:
        with tracer.start_as_current_span("request"):
            async with http_client() as c:
                assert (await c.get("/")).status_code == 200
        provider.force_flush(timeout_millis=2000)       # export fails quietly
    finally:
        provider.shutdown()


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
