#!/bin/sh
set -e

# Schema first: Alembic is the only thing allowed to change it.
python -m alembic upgrade head

# Load the catalog into products (idempotent upsert by slug, no API key).
# Replaced by `python -m app.rag.ingest --if-empty` once embeddings live in
# Postgres (chunks table).
python -m app.catalog.sync_sql data/data_1

exec "$@"
