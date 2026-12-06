# Deployment

Nothing is deployed. Local `docker compose` is the reference environment: it runs the whole
system, including observability, with one command and no cloud account. This page shows how
the same topology maps onto AWS, and why Vercel is the wrong fit.

## AWS mapping

| Compose service | AWS | Notes |
|---|---|---|
| `app` | **ECS Fargate** service behind an ALB | Long-running tasks; 1 vCPU / 2–3 GB fits both ONNX models. The scheduler is safe across tasks because jobs take a Redis lock. Health check at `/healthz`. |
| `postgres` (pgvector/pg16) | **RDS for PostgreSQL 16** with the `vector` extension | Alembic runs as a one-off ECS task before deploy. Size the pool to RDS `max_connections` ÷ tasks. |
| `redis` | **ElastiCache for Redis** (or Valkey) | Refresh families, denylist, rate limits, budgets, job locks. Enable TLS (`rediss://`). |
| `otel-collector` | **ADOT collector** as a sidecar in the app task | Same OTLP/HTTP endpoint (`localhost:4318`). Export to **X-Ray**, or keep Jaeger on ECS. |
| `jaeger` | X-Ray, or Jaeger on ECS with OpenSearch storage | |
| Langfuse stack | **Langfuse Cloud**, or Langfuse on ECS (web + worker) with ClickHouse, S3 instead of MinIO, and the RDS/ElastiCache above | The app only needs `LANGFUSE_HOST` and keys. |
| `.env` secrets | **Secrets Manager**, injected as task env | `SECRET_KEY`, `PRIMARY_API_KEY`, DB/Redis URLs, Langfuse keys, SMTP. |
| Image | **ECR**; the CI `docker` job already builds it | Models are baked in at build time, so no runtime downloads. |
| Mail | SES (SMTP interface) | The `SMTP_*` settings already exist. |

Deploying would add these steps:

1. CI pushes to ECR on `main`.
2. A migration task runs `alembic upgrade head`.
3. The ECS service updates (rolling).
4. `python -m app.rag.ingest --if-empty` runs once against a new database.

## Why not Vercel

Vercel's strength is front ends and short-lived serverless or edge functions. SmartReco is the
opposite:

- **Process-held state.** The async connection pool, the LangGraph checkpointer pool and two
  ONNX models (~150 MB) are loaded once and reused. A cold start would reload the models on
  each new instance, and per-invocation pools would exhaust Postgres connections.
- **A scheduler.** APScheduler runs nightly refreshes, digests and re-engagement sweeps in
  process. On Vercel these would have to become cron-triggered functions, each paying the
  cold start.
- **Long requests.** A chat turn can take several seconds of LLM time, plus re-ranking.
- **Stateful dependencies.** Postgres with pgvector and Redis must be reached from somewhere
  anyway, so the app should run next to them.

A reasonable split, if a separate front end ever existed: the UI on Vercel, and this API on
ECS (or Fly.io, Railway or Render for a cheaper demo).
