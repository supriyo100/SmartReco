# Observability

![observability](assets/observability.svg)

Everything lives in `app/observability.py`. `setup_observability(app)` runs once after the
app is created. With no configuration it installs only the latency middleware and `/metrics`.

## Traces → Jaeger (`make up-obs`)

- An exporter is installed only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Otherwise one log
  line says tracing is off.
- `TracerProvider(service.name=OTEL_SERVICE_NAME)` → `BatchSpanProcessor` → OTLP/HTTP → the
  collector (`infra/otel-collector.yaml`: `memory_limiter` → `batch` → `otlp/jaeger`) →
  Jaeger at http://localhost:16686.
- Auto-instrumented: FastAPI (server spans), SQLAlchemy (connect + every statement), httpx
  (calls to LLM providers) and Redis.
- Manual spans: `llm.{kind}` around every `complete()`, with attributes:
  - `gen_ai.operation.name`, `gen_ai.system`, `gen_ai.response.model`
  - `gen_ai.usage.input_tokens` / `output_tokens`
  - `smartreco.prompt` (`name@version`) and `smartreco.llm.cost_usd`

![jaeger](assets/jaeger-trace.png)

## LLM traces → Langfuse (`make up-full`)

- Langfuse v3 runs self-hosted: web, worker, ClickHouse and MinIO. It reuses the core Postgres
  (database `langfuse`) and Redis (db 1).
- The project and its API keys are seeded headless (`LANGFUSE_INIT_*`):
  - API keys: `pk-lf-local` / `sk-lf-local`
  - login: `admin@smartreco.local` / `smartreco-admin`
- The Python SDK (v5) is built with the **app's** `TracerProvider` and
  `should_export_span=export_to_langfuse`. That filter drops every span from an
  `opentelemetry.instrumentation.*` scope. The result:
  - Jaeger has everything.
  - Langfuse has only LLM generations, agent spans and tool spans.
  - The trace id is shared.
- `llm_generation()` records the model, input, output, prompt version, token usage and cost.
  The chat agent passes `langchain_callbacks()` (the Langfuse LangChain handler), so the
  agent's steps and tool calls appear as a tree.
- `python -m evals.golden --langfuse` syncs the golden set as a dataset and records each run's
  metrics as scores.

## Metrics — `GET /metrics`

| Series | Type | Labels |
|---|---|---|
| `http_request_duration_seconds` | histogram | route, method, status |
| `llm_tokens_total` | counter | provider, model, kind |
| `llm_cost_usd_total` | counter | provider, model, kind |
| `budget_rejections_total` | counter | — |
| `rerank_latency_seconds` | histogram | mode |

## Logs

A `LogRecordFactory` adds `trace_id` to every record (`-` outside a span). The format is
`%(asctime)s %(levelname)s %(name)s [trace=%(trace_id)s] %(message)s`, so a log line can be
pasted straight into Jaeger's trace search.

## Verifying it

```bash
make up-obs
curl -s localhost:8000/search?q=kubernetes >/dev/null
curl -s "localhost:16686/api/traces?service=smartreco&limit=1" | jq '.data[0].spans[].operationName'
```

Verified during development: a `GET /search` trace arrived with server, connect and SQL
spans, and `/metrics` exposed the series above. The Langfuse stack is covered by unit tests
with the SDK. It was not exercised live on the development machine because of the RAM it
needs.
