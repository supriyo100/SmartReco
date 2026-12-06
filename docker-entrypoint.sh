#!/bin/sh
set -e

# Schema first: Alembic is the only thing allowed to change it.
python -m alembic upgrade head

# Load and embed the catalog (settings.CATALOG) on first start only. Products
# and their vector chunks are written in one transaction; models were baked
# into the image at build time, so this needs no network.
python -m app.rag.ingest --if-empty

exec "$@"
