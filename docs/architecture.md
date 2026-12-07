# Architecture

![architecture](assets/architecture.svg)

SmartReco is **one FastAPI process** backed by **Postgres 16 with pgvector** and **Redis 7**.
Observability services are opt-in compose profiles. The process holds everything that is
expensive to set up: the async connection pool, both ONNX models, the LangGraph checkpointer
pool and the scheduler. That is why it is a long-running service and not serverless functions
(see [deployment.md](deployment.md)).

## Runtime topology

| Compose profile | Services | Started by |
|---|---|---|
| (none) | `app`, `postgres` (pgvector/pg16), `redis` | `make up` |
| `obs` | `otel-collector`, `jaeger` | `make up-obs` |
| `llmobs` | `langfuse-web`, `langfuse-worker`, `clickhouse`, `minio` | `make up-full` |

Langfuse reuses the core Postgres (database `langfuse`, created by `infra/postgres-init.sql`)
and Redis (db 1).

The app container's entrypoint runs `alembic upgrade head`, then
`python -m app.rag.ingest --if-empty`. The ONNX models are downloaded when the image is
built (`python -m app.rag.embed --warm`), so the container never fetches anything at
runtime.

## Request path

| Stage | Component | Notes |
|---|---|---|
| Middleware | OTel FastAPI instrumentation → `identity_middleware` → Prometheus latency | Identity decodes the JWT without touching the DB. |
| Router dependencies | `verify_csrf` on every router except the JSON auth API and tracking | |
| Route dependencies | `get_db` (one `AsyncSession` per request: commit on success, rollback on error), `get_current_user` / `optional_user`, `require_role("admin")`, `rate_limit(name, n, window)` | |
| Error handling | `RedisError` → 503 | |

## The pool

`app/db/session.py` configures the async engine (`postgresql+psycopg`) with these settings:

| Setting | Value |
|---|---|
| `pool_size` | 10 |
| `max_overflow` | 20 |
| `pool_timeout` | 30 s |
| `pool_recycle` | 1800 s |
| `pool_pre_ping` | on |

All of them come from settings. Request handlers get their session through `Depends(get_db)`.
Background jobs use `session_scope()`. The LangGraph checkpointer has its own small
`psycopg_pool.AsyncConnectionPool`, because `AsyncPostgresSaver` needs raw psycopg
connections.

## Components

| Package | Responsibility |
|---|---|
| `app/auth/` | tokens (JWT + refresh families), cookies, dependencies, routes, admin CLI |
| `app/rag/` | ingest, embeddings (bge-small, memoised), SPLADE sparse vectors (optional), hybrid search, re-ranking |
| `app/harness/` | `complete()`, prompt registry and templates, typed tools, budget, guardrails |
| `app/chat/` | the agent (`create_agent` + middleware), tools, checkpointer, routes |
| `app/agent/` | the recommendation pipeline, trigger planner, providers and circuit breaker, retry |
| `app/approvals/` | the human approval queue, executors registered by kind |
| `app/scheduler/` | APScheduler jobs, each inside a Redis `job_lock` |
| `app/tracking/` | behaviour events (`tracker.js` → `/api/events`) |
| `app/observability.py` | tracing, Langfuse, metrics, log correlation |

## Data model (Postgres)

| Group | Tables |
|---|---|
| Users | `users`, `user_profiles`, `resume_analyses`, `enrollments` |
| Catalog and RAG | `products` (+ generated `search_tsv`, GIN index), `chunks` (`vector(384)`, HNSW index; `sparsevec(30522)` SPLADE, nullable, no index) |
| Behaviour and recommendations | `events`, `recommendations`, `agent_runs` |
| Chat | `conversations`, `chat_messages`, plus LangGraph checkpoint tables (created by `.setup()` and excluded from Alembic) |
| Operations | `llm_call_log`, `digest_log`, `pending_approvals`, `settings` (admin-editable, secrets Fernet-encrypted) |

## Redis keys

| Key | Purpose | TTL |
|---|---|---|
| `rt:{sha256}` | refresh token: user, role, family, `used` | 7 d |
| `rtfam:{family}` | family revoked flag | 7 d |
| `deny:{jti}` | revoked access token | until its `exp` |
| `rl:{name}:{who}:{window}` | fixed-window rate limit counter | window |
| `budget:{user}:{YYYYMMDD}` | daily token spend | ~1 d |
| `lock:{job}` | scheduler single-run lock (token-checked release) | job TTL |

## The two "agents"

| | Recommendation pipeline (`app/agent/graph.py`) | Chat agent (`app/chat/agent.py`) |
|---|---|---|
| Shape | linear: retrieve → rank → generate → validate → store | loop: the model picks the next step |
| Framework | a plain async function | LangChain `create_agent` (LangGraph) |
| State | `agent_runs` row per run | Postgres checkpointer per thread |
| Human input | none | HITL interrupt before profile writes |
| Trigger | deterministic planner over behaviour | the user's message |

Both go through the same harness: `complete()` and the provider chain, budgets, prompts and
tracing. The pipeline uses a graph framework only where the problem is actually shaped like a
graph.
