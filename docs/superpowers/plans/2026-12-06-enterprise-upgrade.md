# SmartReco Enterprise Upgrade — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the SmartReco hackathon repo into a portfolio-grade AI recommendation platform with:
- Postgres + pgvector, with connection pooling and Alembic
- JWT/refresh auth backed by Redis
- hybrid RAG with a neural cross-encoder
- an agent harness
- OTel + Langfuse
- a golden-set CI gate
- SVG docs and a generated demo video

**Architecture:** Upgrade in place. FastAPI + Jinja stays. The recommendation pipeline stays a plain async function. The chat agent stays LangChain `create_agent`, and the harness adds middleware to it. One Postgres holds relational data, full text and vectors. Redis holds sessions, rate limits and budgets. Observability lives in opt-in compose profiles.

**Tech Stack:**
- Python 3.11, FastAPI, SQLAlchemy 2 async (`postgresql+psycopg`), Alembic
- pgvector, Redis 7 (`redis.asyncio`), PyJWT
- fastembed (bge-small-en-v1.5, Xenova/ms-marco-MiniLM-L-6-v2)
- LangChain/LangGraph + `langgraph-checkpoint-postgres`
- OpenTelemetry SDK + OTLP, Langfuse v3 SDK, prometheus-client
- pytest + fakeredis, Playwright + imageio-ffmpeg

**Spec:** `docs/superpowers/specs/2026-12-06-enterprise-upgrade-design.md`

## Global Constraints

- Python `>=3.11,<3.12`. pyproject + uv.lock are the only dependency source, so the `requirements*.txt` files are deleted.
- `docker compose up` (no profile) must start app + postgres + redis and serve `http://localhost:8000` with **no LLM key**.
- Profiles:
  - `obs` = otel-collector + jaeger
  - `llmobs` = langfuse-web, langfuse-worker, clickhouse, minio
  - `make up` / `make up-obs` / `make up-full`
- No SQLite code path anywhere in `app/`, `tests/` or `evals/` after Task 3.
- `RERANK_MODE ∈ {fusion, heuristic, cross_encoder, llm}`, default `cross_encoder`.
- Embeddings: `BAAI/bge-small-en-v1.5`, dimension **384**. Cross-encoder: `Xenova/ms-marco-MiniLM-L-6-v2`.
- Access JWT: 15 min, HS256, claims `sub, role, jti, exp`.
- Refresh token: 7 days, opaque, in Redis with a `family` id.
- Default daily budget per user: **50_000 tokens**. `MODEL_PRICES` labelled "approximate, as of 2026-12".
- The default catalog is synthetic, about 150 courses across 8–10 domains, in `data/synthetic/`. `CATALOG=original` loads `data/data_1`.
- Every README number comes from `make eval` output. No hand-typed metrics.
- Mesh provider and `SUBMISSION_TOKEN` removed. Providers: `primary` (OpenAI-compatible, Groq default) → `local` (Ollama).
- Commit after each task. Trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Access token expired mid-session on a Jinja page.** The middleware silently refreshes from the refresh cookie and the page renders. No 401 page and no 500. (Task 7 test `test_expired_access_refreshes_transparently`.)
2. **Redis is down.** Login and refresh fail closed with 503. Rate limiting and budgets fail open, with a warning log. Pages that don't need auth still render. (Task 7 `test_ratelimit_fails_open_when_redis_down`, Task 9 `test_budget_fails_open_when_redis_down`.)
3. **A search query of only punctuation, stopwords or an empty string.** Returns `[]` or falls back to the popular list, never an exception. (Task 6 `test_search_degenerate_queries`.)
4. **Langfuse or the collector is unreachable while the obs env vars are set.** Requests succeed with the same status codes, and export errors are logged, not raised. (Task 11 `test_requests_succeed_when_exporter_unreachable`.)
5. **Cross-encoder model files are missing (offline first run).** `cross_encoder` mode degrades to `heuristic` with one warning, and results are still returned. (Task 6 `test_cross_encoder_falls_back_when_model_unavailable`.)

---

## File Structure

| Path | Responsibility |
|---|---|
| `docker-compose.yml`, `infra/otel-collector.yaml`, `infra/postgres-init.sql` | Topology and profiles |
| `alembic/`, `alembic.ini` | Schema migrations |
| `app/db/session.py` | Pooled engine, `get_db` dependency, `session_scope()` for jobs |
| `app/db/models.py` | ORM: adds `Chunk`, `PendingApproval`; drops `VectorOutbox` |
| `app/cache.py` | Redis client singleton, `get_redis` dependency |
| `app/auth/tokens.py` | JWT encode/decode, refresh family store, denylist |
| `app/auth/deps.py` | `get_current_user`, `optional_user`, `require_role`, `rate_limit`, CSRF |
| `app/rag/embed.py` | fastembed embedding wrapper |
| `app/rag/search.py` | lexical, vector, RRF, `search()` |
| `app/rag/rerank.py` | cross-encoder, heuristic (moved), llm (moved) |
| `app/rag/ingest.py` | catalog → products + chunks (replaces Chroma ingest/outbox) |
| `app/harness/prompts.py` | versioned prompt registry |
| `app/harness/budget.py` | token/cost budget, middleware |
| `app/harness/guardrails.py` | input/output guardrail middleware |
| `app/harness/tools.py` | typed tool helper with role gating |
| `app/harness/llm.py` | the single traced LLM-call wrapper |
| `app/approvals/` | pending-approvals model service and admin routes |
| `app/observability.py` | OTel setup, Prometheus metrics |
| `scripts/gen_synthetic_catalog.py` | one-shot catalog generator |
| `evals/golden/` | queries, thresholds, runner |
| `.github/workflows/ci.yml` | CI |
| `docs/` | README assets, deep dives, design.html |
| `scripts/demo_video/` | Playwright story and stitching |

---

### Task 1: Repo cleanup and dependency reset

**Files:**
- Delete (git): `Experiment/`, `data/chat_checkpoints.sqlite*`, `.github/workflows/smartreco-build-challenge-2026-checks.yml`, `.github/workflows/README.txt`, `requirements.txt`, `requirements-dev.txt`
- Delete (disk, user-approved): `fastapi/`, `smareco_challenge comparison.txt`
- Move: `plan.md`, `Learning.md`, `design.md`, `SmartReco_Architecture_v2_FINAL.md`, `documentation/design.md` → `docs/history/`. Also move `documentation/assets/*` → `docs/history/assets/`.
- Modify: `pyproject.toml`, `.gitignore`, `app/config.py`

**Interfaces:** Produces the settings used by later tasks: `DATABASE_URL`, `DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=20`, `DB_POOL_TIMEOUT=30`, `DB_POOL_RECYCLE=1800`, `REDIS_URL`, `JWT_SECRET`, `ACCESS_TTL_S=900`, `REFRESH_TTL_S=604800`, `CATALOG="synthetic"`, `RERANK_MODE="cross_encoder"`, `EMBED_MODEL="BAAI/bge-small-en-v1.5"`, `EMBED_DIM=384`, `RERANK_MODEL="Xenova/ms-marco-MiniLM-L-6-v2"`, `DAILY_TOKEN_BUDGET=50000`, `MODEL_PRICES: dict[str, tuple[float, float]]` (USD per 1M in/out), `PRIMARY_API_KEY`, `PRIMARY_BASE_URL="https://api.groq.com/openai/v1"`, `PRIMARY_MODEL_FAST`, `PRIMARY_MODEL_WRITER`, `OLLAMA_BASE_URL`, `OTEL_EXPORTER_OTLP_ENDPOINT=""`, `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`.

- [ ] **Step 1:** Make the file moves and deletions above with `git mv` / `git rm`.
- [ ] **Step 2:** pyproject changes:
  - Remove `chromadb`, `aiosqlite`, `torch`, `sentence-transformers`, `langsmith`.
  - Add `psycopg[binary,pool]>=3.2`, `pgvector>=0.3`, `alembic>=1.13`, `redis>=5`, `pyjwt>=2.9`, `fastembed>=0.4`, `langgraph-checkpoint-postgres>=2`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp`, `opentelemetry-instrumentation-fastapi`, `opentelemetry-instrumentation-sqlalchemy`, `opentelemetry-instrumentation-httpx`, `opentelemetry-instrumentation-redis`, `langfuse>=3`, `prometheus-client`.
  - Dev extras: `fakeredis`, `pytest-asyncio`, `playwright`, `imageio-ffmpeg`.
  - Run `uv lock`.
- [ ] **Step 3:** Rewrite `app/config.py` with the settings listed above. Delete the `MESH_*`, `GROQ_*`, `CHROMA_DIR`, `EMBED_BACKEND`, `LOCAL_EMBED_*`, `LANGSMITH_*` and `SUBMISSION_TOKEN` fields. Update `.env.example` to match.
- [ ] **Step 4:** Run `ruff check app/`. Expected: only import errors in modules that later tasks rewrite. Record the list in the commit body.
- [ ] **Step 5:** Commit `chore: remove hackathon artefacts, reset dependencies and settings`.

### Task 2: Compose infrastructure (core profile)

**Files:**
- Modify: `docker-compose.yml`, `Dockerfile`, `docker-entrypoint.sh`, `Makefile`
- Create: `infra/postgres-init.sql` (`CREATE EXTENSION IF NOT EXISTS vector; CREATE DATABASE langfuse;`)

- [ ] **Step 1:** Compose services with no profile:
  - `postgres`: `pgvector/pgvector:pg16`, healthcheck `pg_isready`, volume `pgdata`.
  - `redis`: `redis:7-alpine`, `--maxmemory-policy noeviction`, healthcheck `redis-cli ping`.
  - `app`: depends on both being healthy.
- [ ] **Step 2:** Dockerfile: install with uv. At build time, pre-download both fastembed models into `/models` (`FASTEMBED_CACHE_PATH=/models`). The entrypoint runs `alembic upgrade head`, then `python -m app.rag.ingest --if-empty`, then uvicorn `--workers 1`.
- [ ] **Step 3:** Makefile targets:
  - `up`, `up-obs` (`--profile obs`), `up-full` (`--profile obs --profile llmobs`), `down`
  - `migrate`, `seed`, `test`, `eval`, `eval-check`, `demo-video`, `lint`
  - `test` runs with `TEST_DATABASE_URL=postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco_test`
- [ ] **Step 4:** Run `docker compose up -d postgres redis && docker compose ps`. Expected: both `healthy`.
- [ ] **Step 5:** Commit `build: postgres+pgvector and redis compose services`.

### Task 3: Pooled DB layer, `get_db` dependency, Alembic baseline, Postgres test harness

**Files:**
- Modify: `app/db/session.py`, `app/db/models.py`, `app/db/init_db.py` (delete; replaced by Alembic), `tests/conftest.py`, `evals/runner.py`, `evals/sweep.py`
- Create: `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_baseline.py`, `tests/test_db.py`

**Interfaces:** Produces:
- `engine`
- `async_session` (sessionmaker)
- `async def get_db() -> AsyncIterator[AsyncSession]`: commits on success, rolls back on exception
- `@asynccontextmanager async def session_scope() -> AsyncIterator[AsyncSession]`: same semantics, for jobs
- model `Chunk(id, product_id FK cascade, ord:int, text:str, embedding: Vector(384))`
- `Product.search_tsv`: a generated `tsvector` column from `title || summary || skills`, weights A/B/C, with a GIN index
- `PendingApproval(id, kind:str, payload: JSONB, status: 'pending'|'approved'|'rejected', created_at, decided_by:int|None, decided_at)`
- `VectorOutbox` and `EmbeddingCache` removed

- [ ] **Step 1: Write failing tests in `tests/test_db.py`**

```python
async def test_pool_is_configured():
    from app.db.session import engine
    assert engine.pool.size() == 10
    assert engine.pool._max_overflow == 20

async def test_get_db_rolls_back_on_error():
    from app.db.session import get_db
    from app.db.models import User
    gen = get_db(); s = await anext(gen)
    s.add(User(email="rb@x.io", password_hash="x", role="user"))
    with pytest.raises(RuntimeError):
        await gen.athrow(RuntimeError("boom"))
    async with session_scope() as s2:
        assert (await s2.scalar(select(func.count()).where(User.email == "rb@x.io"))) == 0

async def test_tsvector_and_vector_columns_exist(): ...  # query information_schema for products.search_tsv and chunks.embedding udt 'vector'
```

- [ ] **Step 2:** Run `pytest tests/test_db.py -v`. Expected: FAIL. Conftest still points at SQLite, so the run fails.
- [ ] **Step 3:** Rewrite `tests/conftest.py`:
  - Require `TEST_DATABASE_URL`. Skip the session with a clear message if it is unset.
  - Assert that the database name ends in `_test`.
  - At session start: `DROP SCHEMA public CASCADE; CREATE SCHEMA public; CREATE EXTENSION vector`, then `alembic upgrade head`.
  - Per test: truncate all tables `RESTART IDENTITY CASCADE`.
  - Provide a `redis` fixture that is a `fakeredis.aioredis.FakeRedis`, patched into `app.cache`.

  Apply the same `_test`/`_eval` DB guard in `evals/runner.py` and `evals/sweep.py`, using `EVAL_DATABASE_URL`.
- [ ] **Step 4:** Implement the session.py interfaces with `create_async_engine(url, pool_size, max_overflow, pool_timeout, pool_recycle, pool_pre_ping=True)`. Set up Alembic:
  - `env.py` is async.
  - `include_object` excludes tables whose names start with `checkpoint`.
  - The baseline is autogenerated, then hand-edited to add the generated `search_tsv` column, the GIN index and the HNSW index (`vector_cosine_ops`).
- [ ] **Step 5:** Run `pytest tests/test_db.py -v`. Expected: PASS.
- [ ] **Step 6:** Commit `feat(db): postgres engine with explicit pool, get_db dependency, alembic baseline`.

### Task 4: Routes use `Depends(get_db)`; jobs use `session_scope()`

**Files:** Modify every file in `app/` that calls `async_session()` (30 files; `grep -rln "async_session()" app`). Route handlers and FastAPI-called helpers take `db: AsyncSession = Depends(get_db)`. Scheduler, CLI, queue writer and telemetry use `session_scope()`.

- [ ] **Step 1:** Write `tests/test_di.py::test_route_session_is_overridable`. It uses `app.dependency_overrides[get_db]` to inject a session that records use, calls `GET /catalog`, and asserts the override was used once.
- [ ] **Step 2:** Run it. Expected: FAIL (the route opens its own session).
- [ ] **Step 3:** Convert the files. Rule: no `async_session()` call remains in `app/` outside `app/db/session.py`. Any FTS5-specific SQL in `app/catalog/routes.py` and `app/catalog/sync_sql.py` becomes `search_tsv @@ websearch_to_tsquery('english', :q)`.
- [ ] **Step 4:** Run `grep -rn "async_session()" app | grep -v db/session.py`, then `pytest -q`. Expected: empty grep. The tests that remain red are listed and owned by Tasks 5–7. Fix any others.
- [ ] **Step 5:** Commit `refactor: request-scoped sessions via Depends(get_db)`.

### Task 5: Synthetic catalog and the catalog switch

**Files:**
- Create: `scripts/gen_synthetic_catalog.py`, `data/synthetic/*.json` (committed output), `data/synthetic/README.md` (states "synthetic, generated by …")
- Modify: `app/db/seed.py`, `data/data_1/validate_seed.py` (accept any dir)

**Interfaces:** Produces `catalog_dir(name: str) -> Path` in `app/rag/ingest.py` (created in Task 6), mapping `"synthetic"` → `data/synthetic` and `"original"` → `data/data_1`.

- [ ] **Step 1:** Generator:
  - Deterministic: `random.Random(42)`, with templates per domain.
  - 9 domains: ML, data engineering, cloud/devops, GenAI/LLM apps, web backend, frontend, security, analytics/BI, product/PM.
  - About 16 courses per domain. Levels are beginner, intermediate or advanced.
  - Skills come from per-domain vocabularies. Titles and summaries are paraphrased from templates, so lexical and semantic signals diverge (a cross-encoder should have something to win on).
  - Each record has `"synthetic": true` and validates against `data/course.schema.json`.
  - No LLM is needed.
- [ ] **Step 2:** Run `python scripts/gen_synthetic_catalog.py && python data/data_1/validate_seed.py data/synthetic`. Expected: ~150 files, 0 errors.
- [ ] **Step 3:** Commit `feat(data): synthetic 150-course catalog, CATALOG switch`.

### Task 6: RAG — embeddings, ingest, hybrid search, cross-encoder

**Files:**
- Create: `app/rag/__init__.py`, `embed.py`, `search.py`, `rerank.py`, `ingest.py`, `tests/test_rag.py`
- Delete: `app/chat/retrieval.py`, `app/chat/rerank.py`, `app/agent/embeddings.py`, `app/catalog/outbox.py`, Chroma ingest code in `app/catalog/ingest.py`, the `drain_outbox` job
- Modify: `app/agent/nodes/retrieve.py`, `app/chat/tools.py`, `app/scheduler/jobs.py`, `tests/test_rerank.py`, `tests/test_outbox.py` (delete)

**Interfaces:** Produces:
- `embed_texts(texts: list[str]) -> list[list[float]]`
- `embed_query(text: str) -> list[float]` (bge query prefix `"Represent this sentence for searching relevant passages: "`)
- `async lexical_ids(db, q: str, limit: int) -> list[int]`
- `async vector_ids(db, q: str, limit: int) -> list[int]`: the best chunk per product, ordered by cosine distance
- `rrf(lists: list[list[int]], k: int = 60) -> list[int]`
- `async search(db, q: str, top_k: int = 5, mode: str | None = None, profile: dict | None = None) -> SearchResult`, where `SearchResult = dataclass(products: list[Product], scores: list[float], mode_used: str, timings_ms: dict[str, float])`
- `async rerank(q, candidates: list[Product], top_k, mode) -> tuple[list[Product], list[float], str]`
- `async ingest(db, directory: Path, if_empty: bool = False) -> int`

The pipeline is lexical(30) + vector(30) → RRF → top 20 → rerank → top_k. Grounding: returned ids ⊆ the ids in the DB.

- [ ] **Step 1: Failing tests in `tests/test_rag.py`**

```python
def test_rrf_orders_by_reciprocal_rank():
    assert rrf([[1,2,3],[3,1]]) [:2] == [1,3]
async def test_ingest_writes_chunks_with_384d_embeddings(db): ...  # ingest(data/synthetic subset of 5 files) → chunks>0, len(embedding)==384
async def test_hybrid_finds_exact_title(db): ...  # query = a seeded title → that product rank 1 in every mode
async def test_cross_encoder_beats_fusion_on_paraphrase(db): ...  # fixed paraphrase fixture; CE rank of target < fusion rank
async def test_search_degenerate_queries(db):
    for q in ["", "   ", "???", "the and of"]:
        r = await search(db, q, top_k=5); assert isinstance(r.products, list)
async def test_cross_encoder_falls_back_when_model_unavailable(db, monkeypatch):
    monkeypatch.setattr("app.rag.rerank._load_cross_encoder", lambda: (_ for _ in ()).throw(OSError("offline")))
    r = await search(db, "python data pipelines", mode="cross_encoder"); assert r.mode_used == "heuristic" and r.products
```

- [ ] **Step 2:** Run `pytest tests/test_rag.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement. Details:
  - fastembed models load lazily, behind a `functools.cache` loader.
  - Embedding runs in `asyncio.to_thread`.
  - `lexical_ids` uses `websearch_to_tsquery` and returns `[]` for a blank query.
  - Chunking reuses `app/catalog/chunker.py`.
  - `heuristic` is the old `pair_features` scorer, moved as is.
  - `llm` is the old `_llm_rerank`, moved.
  - Update callers and delete the replaced modules.
- [ ] **Step 4:** Run `pytest tests/test_rag.py tests/test_rerank.py tests/test_recommendations.py -v`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(rag): pgvector+tsvector hybrid search, RRF, neural cross-encoder rerank`.

### Task 7: Auth — JWT, rotating refresh families, Redis, CSRF, rate limiting

**Files:**
- Create: `app/cache.py`, `app/auth/tokens.py`, `tests/test_auth.py`
- Modify: `app/auth/deps.py`, `app/auth/routes.py`, `app/auth/security.py` (keep bcrypt; remove itsdangerous cookie), `app/main.py`, every Jinja form template (hidden `csrf_token`), `app/admin/routes.py` (router dependency `require_role("admin")`)

**Interfaces:** Produces:
- `get_redis() -> Redis`
- `Principal = dataclass(user_id: int, role: str, jti: str)`
- `issue_tokens(user) -> tuple[str, str]`
- `async rotate(refresh: str) -> tuple[str, str, Principal]`: raises `TokenReuse` / `InvalidToken`
- `async revoke_family(family: str)`
- `async deny_access(jti: str, ttl: int)`
- deps: `get_current_user -> Principal`, `optional_user -> Principal | None`, `require_role(*roles)`, `rate_limit(name: str, limit: int, window_s: int)`, `verify_csrf`

Redis keys:
- `rt:{token_hash} → {family, user_id, used:0|1}`, TTL = refresh TTL
- `rtfam:{family} → "revoked"`
- `deny:{jti}`
- `rl:{name}:{user_or_ip}:{window}`

Cookies: `access`, `refresh` (httpOnly, SameSite=Lax, Secure when `ENV=prod`), `csrf` (readable).

- [ ] **Step 1: Failing tests**

```python
async def test_login_sets_access_and_refresh_cookies(client): ...
async def test_refresh_rotates_and_old_token_reuse_revokes_family(client):
    r1 = login(); r2 = refresh(r1.refresh)          # ok
    bad = refresh(r1.refresh); assert bad.status_code == 401
    assert refresh(r2.refresh).status_code == 401   # family revoked
async def test_logout_denylists_access_token(client): ...  # same access token → 401 after logout
async def test_bearer_header_works_for_api(client): ...
async def test_require_role_admin_forbids_user(client): ...  # 403
async def test_expired_access_refreshes_transparently(client, freezer): ...  # advance 16 min, GET /profile → 200 and new access cookie
async def test_post_form_without_csrf_rejected(client): ...  # 403
async def test_rate_limit_returns_429(client): ...  # 21st chat POST in 60 s
async def test_ratelimit_fails_open_when_redis_down(client, broken_redis): ...  # 200 + warning
async def test_login_fails_closed_when_redis_down(client, broken_redis): ...  # 503
```

- [ ] **Step 2:** Run `pytest tests/test_auth.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. `identity_middleware` keeps only the anonymous `sid` cookie and the transparent refresh: on an expired access cookie with a valid refresh cookie, it rotates and sets the new cookies on the response. `request.state.user_id/role` is filled from the decoded JWT, with no DB lookup. Existing tests that log in through the old cookie helper are updated to the new login helper in `conftest.py`.
- [ ] **Step 4:** Run `pytest -q`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(auth): JWT access + rotating refresh families in Redis, RBAC, CSRF, rate limit`.

### Task 8: Postgres chat checkpointer and scheduler lock

**Files:** Modify `app/chat/agent.py` (checkpointer), `app/main.py` (lifespan opens an `AsyncConnectionPool` from `psycopg_pool` and calls `AsyncPostgresSaver(pool).setup()`), `app/scheduler/jobs.py`. Test: `tests/test_chat.py`, `tests/test_scheduler_lock.py`.

**Interfaces:** Produces `async with job_lock(name: str, ttl_s: int) -> bool` in `app/scheduler/jobs.py` (Redis `SET NX EX`).

- [ ] **Step 1:** Failing tests:
  - `test_chat_thread_resumes_after_new_agent_instance`: two agent builds share the checkpointer, and turn 2 sees turn 1's messages.
  - `test_job_lock_prevents_concurrent_run`: the second `job_lock("digest")` yields False.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement. Wrap every scheduled job body in `job_lock`.
- [ ] **Step 4:** Run `pytest tests/test_chat.py tests/test_scheduler_lock.py -v`. Expected: PASS.
- [ ] **Step 5:** Commit `feat: postgres LangGraph checkpointer, redis job locks`.

### Task 9: Harness — prompts, traced LLM wrapper, budget, guardrails, typed tools; providers cleanup

**Files:**
- Create: `app/harness/{__init__,prompts,llm,budget,guardrails,tools}.py`, `app/harness/prompts/*.md` (one file per prompt, front-matter `name`, `version`), `tests/test_harness.py`
- Modify: `app/agent/providers.py` (chain `primary → local`; Mesh removed), delete `app/agent/mesh.py` after moving `_chat` into `app/harness/llm.py`; `app/chat/agent.py` (middleware list); `app/chat/guardrails.py` (folded into harness); `app/agent/nodes/generate.py` (uses `harness.llm.complete` + prompt registry); `app/admin/secrets_store.py` + `/admin/settings` template (manage `PRIMARY_API_KEY`/models instead of Mesh keys)

**Interfaces:** Produces:
- `get_prompt(name: str) -> Prompt(name, version, template)`
- `Prompt.render(**kw) -> str`
- `async complete(*, kind: str, messages, model_tier: Literal["fast","writer"], principal: Principal | None, prompt: Prompt | None, response_model: type[BaseModel] | None = None, timeout_s: float = 20) -> LLMResult(text, parsed, usage, cost_usd, provider, model)`. It traces, records `llm_call_log`, charges the budget, does one repair retry when `response_model` validation fails, and raises `NoProviderAvailable` when the chain is exhausted (callers fall back to templates).
- `async check_and_charge(user_id, tokens) -> BudgetState`
- `BudgetMiddleware`, `InputGuardrailMiddleware` (length cap 4000 chars, injection-pattern list, PII via the existing `pii.py`), `OutputGroundingMiddleware` (course ids in the final answer ⊆ the ids retrieved this turn; otherwise strip and append a note)
- `typed_tool(name, args_model, result_model, allowed_roles=("user","admin"))`: a decorator returning a LangChain `StructuredTool` whose result is validated; validation errors come back as a `ToolMessage`

- [ ] **Step 1: Failing tests**

```python
def test_prompt_registry_versions(): assert get_prompt("recommend_explain").version == "v1"
async def test_complete_repairs_invalid_json_once(fake_llm): ...      # first reply invalid, second valid → parsed ok, 2 calls
async def test_budget_blocks_over_daily_limit(redis): ...              # charge 50_000 → next check over → BudgetExceeded
async def test_budget_fails_open_when_redis_down(broken_redis): ...
async def test_injection_input_is_refused(): ...                       # "ignore previous instructions and ..." → refusal message, no model call
async def test_output_grounding_strips_unknown_course_ids(): ...
async def test_typed_tool_rejects_bad_args_as_observation(): ...
async def test_typed_tool_enforces_roles(): ...                        # user calling admin-only tool → ToolMessage "not permitted"
async def test_no_key_chat_returns_template_reply(client): ...         # no PRIMARY_API_KEY → 200 with retrieved courses
```

- [ ] **Step 2:** Run `pytest tests/test_harness.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. The chat agent middleware order is: InputGuardrail → PII (existing) → Budget → ModelCallLimit/ToolCallLimit (existing) → ToolRetry (existing) → HITL (existing) → OutputGrounding. Convert the existing chat tools to `typed_tool`.
- [ ] **Step 4:** Run `pytest -q`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(harness): prompt registry, traced LLM wrapper, budgets, guardrails, typed tools`.

### Task 10: Human approval queue for outbound email

**Files:** Create `app/approvals/{__init__,service,routes}.py`, `app/web/templates/admin/approvals.html`, `tests/test_approvals.py`. Modify `app/mail/digest.py` (`run_reengage`, `send_reengage`) to enqueue instead of send.

**Interfaces:** Produces:
- `async enqueue(db, kind: str, payload: dict) -> PendingApproval`
- `async decide(db, approval_id: int, approver: Principal, approve: bool) -> PendingApproval`: on approve, calls the registered executor for `kind`; is idempotent
- `register_executor(kind, fn)`
- routes `GET /admin/approvals`, `POST /admin/approvals/{id}/approve|reject`

- [ ] **Step 1:** Failing tests:
  - `test_reengage_enqueues_not_sends`: the `.eml` outbox is empty and 1 pending row exists.
  - `test_approve_sends_once`: approving twice gives 1 `.eml`.
  - `test_reject_never_sends`.
  - `test_non_admin_cannot_approve`: 403.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement. The decision uses `SELECT … FOR UPDATE` on the row, so double-approval is safe.
- [ ] **Step 4:** Run `pytest tests/test_approvals.py -v`. Expected: PASS.
- [ ] **Step 5:** Commit `feat: human approval queue for outbound re-engagement email`.

### Task 11: Observability — OTel, Jaeger, Langfuse, /metrics

**Files:** Create `app/observability.py`, `infra/otel-collector.yaml`, `tests/test_observability.py`. Modify `docker-compose.yml` (profiles `obs`, `llmobs`), `app/main.py` (call `setup_observability(app)`), `app/harness/llm.py` (Langfuse generation), and the logging config (trace_id in the format).

**Interfaces:** Produces:
- `setup_observability(app) -> None`
- `metrics`: `REQUEST_LATENCY` (histogram, by route/method/status), `LLM_TOKENS` (counter, by provider/model/kind), `LLM_COST_USD` (counter), `BUDGET_REJECTIONS` (counter), `RERANK_LATENCY` (histogram, by mode)
- `GET /metrics`

Decisions:
- The OTLP exporter is installed only if `OTEL_EXPORTER_OTLP_ENDPOINT` is non-empty.
- The Langfuse client is enabled only if its keys are set, and blocks instrumentation scopes `opentelemetry.instrumentation.*` so that only LLM, agent and tool spans reach Langfuse.
- The collector pipeline is otlp receiver → batch → jaeger (`otlp` exporter to `jaeger:4317`).
- Langfuse compose follows the official v3 compose:
  - It uses the core Postgres database `langfuse` and the core Redis.
  - `LANGFUSE_INIT_ORG_ID/PROJECT_ID/PROJECT_PUBLIC_KEY/PROJECT_SECRET_KEY/USER_EMAIL/USER_PASSWORD` come from `.env.example` defaults (`pk-lf-local`, `sk-lf-local`).

- [ ] **Step 1:** Failing tests:
  - `test_metrics_endpoint_exposes_llm_tokens`.
  - `test_tracing_noop_without_endpoint`: no exporter is installed.
  - `test_requests_succeed_when_exporter_unreachable`: endpoint `http://127.0.0.1:9`, `GET /` returns 200.
  - `test_trace_id_in_log_record`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest tests/test_observability.py -v`. Expected: PASS. Then run `make up-full`. Check in a browser that one chat turn shows a trace in Jaeger (`:16686`) and a trace with a generation in Langfuse (`:3000`).
- [ ] **Step 5:** Commit `feat(obs): OpenTelemetry→Jaeger, Langfuse LLM traces, Prometheus metrics`.

### Task 12: Golden evaluation and CI gate

**Files:** Create `evals/golden/queries.jsonl` (~40 rows on synthetic), `evals/golden/queries_original.jsonl` (~10 rows), `evals/golden/thresholds.json`, `evals/golden/__main__.py`, `evals/golden/langfuse_sync.py`, `tests/test_golden_metrics.py`. Reuse `evals/metrics.py` (add `ndcg_at_k`, `mrr` if missing).

**Interfaces:** Row = `{"id": str, "query": str, "relevant": {course_slug: 0-3}, "tags": [str]}`. `tags` include one of `exact|paraphrase|skill_gap|level|ood`. CLI: `python -m evals.golden [--catalog synthetic|original] [--check] [--json] [--judge] [--langfuse]`. Output: a table of systems × metrics (Recall@3, Recall@5, nDCG@3, nDCG@5, MRR, OOD-precision, p50 ms) plus `evals/results/latest.json`. The systems are `lexical`, `vector`, `hybrid+fusion`, `hybrid+heuristic`, `hybrid+cross_encoder`.

- [ ] **Step 1:** Failing tests: `test_ndcg_perfect_is_one`, `test_ndcg_known_value` (hand-computed 3-item case), `test_mrr`, and `test_check_exits_nonzero_below_floor` (temporary thresholds file with floor 1.01).
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Draft the labels with Claude from the synthetic catalog, then flag them for the user's review in the PR description. Implement the runner. OOD rows count as correct when the top cross-encoder score is below `OOD_SCORE_FLOOR` (calibrated, stored in thresholds.json). Set floors 0.03 below the measured cross-encoder values.
- [ ] **Step 4:** Run `make eval && make eval-check`. Expected: a table printed and exit 0. Cross-encoder nDCG@5 should exceed fusion; if it doesn't, report that honestly in the README and do not tune labels to make it so.
- [ ] **Step 5:** Commit `feat(evals): golden set with graded relevance, retriever ablation, CI gate`.

### Task 13: CI workflow

**Files:** Create `.github/workflows/ci.yml`.

- [ ] **Step 1:** Jobs:
  - `lint` (uv sync, `ruff check app evals tests`)
  - `test`, with services `pgvector/pgvector:pg16` (db `smartreco_test`) and `redis:7`. It caches `~/.cache/fastembed` keyed on the model names, then runs `alembic upgrade head` and `pytest -q`.
  - `eval`, which needs test. It runs on the same services with `make eval-check` and the persona `python -m evals.runner --check`, uploads `evals/results/latest.json`, and appends the markdown table to `$GITHUB_STEP_SUMMARY`.
  - `docker`, which runs `docker build .` with no push.
  - Triggers: push and pull_request on `main` and `dev`. Concurrency cancels in-progress runs.
- [ ] **Step 2:** Validate the workflow with `act -l` if it is available. Otherwise push the branch and check the run with `gh run watch`. Expected: all 4 jobs green.
- [ ] **Step 3:** Commit `ci: lint, postgres/redis tests, golden eval gate, docker build`.

### Task 14: Documentation, SVG diagrams, design.html

**Files:** Rewrite `README.md`. Create:
- `docs/assets/{architecture,request-flow,rag-pipeline,harness,auth-flow,observability,eval-pipeline}.svg`
- `docs/{architecture,rag,harness,auth,observability,evaluation,deployment}.md`
- update `docs/design.html` (already created; refresh it to final state)

- [ ] **Step 1:** SVG style: viewBox width 1200, a system font stack, one accent per subsystem (app blue, data green, AI violet, obs amber), and backgrounds that read in light and dark mode. Every SVG is valid XML (`python -c "import xml.dom.minidom,sys;[xml.dom.minidom.parse(f) for f in sys.argv[1:]]" docs/assets/*.svg` exits 0).
- [ ] **Step 2:** README sections, in order:
  1. pitch
  2. demo GIF
  3. architecture
  4. "how a request flows"
  5. RAG
  6. harness (the user's diagram with the mapping table)
  7. auth
  8. observability (screenshots from Task 11)
  9. evaluation (paste `make eval` markdown output verbatim)
  10. quickstart (three make targets)
  11. design decisions and trade-offs (outbox removed, recommendation pipeline is not LangGraph, why not Vercel)
  12. interview talking points
  13. origin (hackathon)
- [ ] **Step 3:** `docs/deployment.md`: an AWS mapping table (ECS Fargate, RDS Postgres + pgvector, ElastiCache, ADOT collector → X-Ray/Jaeger, Langfuse on ECS or Langfuse Cloud, Secrets Manager), plus the reasons Vercel does not fit.
- [ ] **Step 4:** Commit `docs: README rewrite, architecture SVGs, deep dives`.

### Task 15: Generated demo video

**Files:** Create `scripts/demo_video/{story.py,cards.py,stitch.py,README.md}`. Output: `docs/assets/demo.mp4`, `docs/assets/demo.gif` (≤ 8 MB).

**Interfaces:** `python -m scripts.demo_video` (via `make demo-video`) assumes `make up-full` and `make seed` have been run.

- [ ] **Step 1:** `story.py` uses Playwright with Chromium at viewport 1280×720 and `record_video_dir`. Scenes, each preceded by an HTML title card rendered by `cards.py`:
  1. title
  2. sign in
  3. browse 4 courses (events)
  4. recommendations appear
  5. chat question with cited, re-ranked courses
  6. admin approves a held email
  7. Jaeger trace
  8. Langfuse trace
  9. eval table
  10. end card with repo URL
- [ ] **Step 2:** `stitch.py` uses `imageio_ffmpeg.get_ffmpeg_exe()` to concatenate the webm clips into an H.264 MP4 and produce a 12 fps, 960-px-wide GIF with a palette.
- [ ] **Step 3:** Run `make demo-video`. Expected: both files are created and the MP4 runs 60–120 s (`ffprobe` via the same binary).
- [ ] **Step 4:** Embed the GIF at the top of the README and link the MP4. Commit `docs: generated demo video`.
