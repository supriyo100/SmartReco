.PHONY: dev seed test lint init validate catalogue ingest \
        eval eval-ablate eval-check eval-semantic

# Override to point every target at your own course files, e.g.:
#   make ingest DATA_DIR=data/my_courses
DATA_DIR ?= data/data_1

init:
	python -m app.db.init_db

seed:
	python -m app.db.seed

# Run after EVERY curated course — structure (course.schema.json) + curation
# rules. Errors block ingest; warnings are prompts to confirm, not to silence.
validate:
	python data/data_1/validate_seed.py $(DATA_DIR)

# One summary row per course -> data/courses_catalogue.json. The curation
# TRACKER (what is in the catalog, what is still wrong with it) — not to be
# confused with data/catalog.index.json, the runtime Tier-3 document lookup that
# ingest writes. `--check` fails when the tracker is stale, e.g. after a cohort
# date silently passes into history.
catalogue:
	python -m app.catalog.catalogue $(DATA_DIR)

# Chunk -> embed (batched) -> Chroma, plus data/catalog.index.json for Tier-3
# generate-time injection. --dry-run needs no Mesh key.
ingest: validate catalogue
	python -m app.catalog.ingest $(DATA_DIR) --allow-pending

dev:
	uvicorn app.main:app --reload --workers 1

test:
	python -m pytest tests/ -q

# The evaluation. `eval-check` is the CI gate: it exits non-zero when a
# persona's declared expectation stops holding, so a ranking regression fails
# a build instead of quietly changing a number in the README.
eval:
	python -m evals.runner

eval-ablate:
	python -m evals.runner --ablate

eval-check:
	python -m evals.runner --check

eval-semantic:
	python -m evals.runner --semantic

lint:
	ruff check app/ evals/ tests/
