.PHONY: up up-obs up-full down logs infra migrate seed dev catalog test lint eval eval-check eval-personas demo-video

# Every DB-touching target points at the compose Postgres by default.
DATABASE_URL ?= postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco
TEST_DATABASE_URL ?= postgresql+psycopg://smartreco:smartreco@localhost:5432/smartreco_test
CATALOG ?= synthetic
PY ?= uv run python
export DATABASE_URL TEST_DATABASE_URL CATALOG

# ---- stack --------------------------------------------------------------
up:            ## app + postgres + redis
	docker compose up -d --build

up-obs:        ## + otel-collector + jaeger (traces at http://localhost:16686)
	OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318 docker compose --profile obs up -d --build

up-full:       ## + langfuse (http://localhost:3000; heavy: ~4-6 GB RAM)
	OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318 LANGFUSE_PUBLIC_KEY=pk-lf-local \
	  LANGFUSE_SECRET_KEY=sk-lf-local docker compose --profile obs --profile llmobs up -d --build

down:
	docker compose --profile obs --profile llmobs down

logs:
	docker compose logs -f app

# ---- local dev: postgres + redis in compose, app on the host -----------
infra:
	docker compose up -d postgres redis

migrate:
	$(PY) -m alembic upgrade head

seed:
	$(PY) -m app.rag.ingest --catalog $(CATALOG)

dev:
	$(PY) -m uvicorn app.main:app --reload --workers 1 --loop asyncio:SelectorEventLoop  # psycopg async needs a selector loop on Windows

catalog:       ## regenerate the synthetic catalog (deterministic)
	$(PY) scripts/gen_synthetic_catalog.py

# ---- quality ------------------------------------------------------------
test:
	$(PY) -m pytest -q

lint:
	uv run ruff check app/ evals/ tests/ scripts/

eval:          ## golden-set retrieval evaluation (prints the README table)
	$(PY) -m evals.golden

eval-check:    ## CI gate: non-zero exit when a metric drops below its floor
	$(PY) -m evals.golden --check

eval-personas:
	$(PY) -m evals.runner --check

demo-video:    ## needs the app running (make up-obs / dev) and a seeded catalog
	$(PY) -m scripts.demo_video
