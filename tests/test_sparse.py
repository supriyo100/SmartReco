"""SPLADE learned-sparse retrieval: a third retriever beside Postgres full text
and pgvector dense search, fused into the same RRF. Runs the real local ONNX
model (no key, no torch)."""
import pathlib
import shutil

import pytest

from app.rag.sparse import VOCAB_DIM, sparse_literal

SYN = pathlib.Path("data/synthetic")
SUBSET = [
    "securing-llm-applications-essentials",
    "prompt-engineering-and-structured-outputs-essentials",
    "retrieval-augmented-generation-from-scratch-foundations",
    "cloud-security-and-identity-essentials",
    "kubernetes-in-production-foundations",
    "sql-for-data-analysts-applied-projects",
    "time-series-forecasting-hands-on",
    "real-time-streaming-with-kafka-hands-on",
]


@pytest.fixture
async def catalog(tmp_path):
    from app.db.session import session_scope
    from app.rag.ingest import ingest

    for slug in SUBSET:
        shutil.copy(SYN / f"{slug}.json", tmp_path / f"{slug}.json")
    async with session_scope() as db:
        assert await ingest(db, tmp_path) == len(SUBSET)
    return tmp_path


def test_sparse_literal_is_one_based_and_sorted():
    # fastembed token ids are 0-based; pgvector's sparsevec text form is 1-based.
    assert sparse_literal({5: 0.5, 2: 1.25}) == f"{{3:1.25,6:0.5}}/{VOCAB_DIM}"
    assert sparse_literal({}) == f"{{}}/{VOCAB_DIM}"


async def test_ingest_writes_a_sparse_vector_for_every_chunk(catalog):
    from sqlalchemy import func, select

    from app.db.models import Chunk
    from app.db.session import session_scope

    async with session_scope() as db:
        missing = await db.scalar(select(func.count(Chunk.id)).where(Chunk.sparse.is_(None)))
        total = await db.scalar(select(func.count(Chunk.id)))
    assert total > len(SUBSET)
    assert missing == 0


async def test_ingest_backfills_sparse_vectors_on_an_existing_index(catalog):
    """A database ingested before SPLADE existed: `--if-empty` skips the
    catalog but must still fill the new column, or sparse search stays blind."""
    from sqlalchemy import func, select, update

    from app.db.models import Chunk
    from app.db.session import session_scope
    from app.rag.ingest import ingest

    async with session_scope() as db:
        await db.execute(update(Chunk).values(sparse=None))
    async with session_scope() as db:
        assert await ingest(db, catalog, if_empty=True) == 0
    async with session_scope() as db:
        missing = await db.scalar(select(func.count(Chunk.id)).where(Chunk.sparse.is_(None)))
    assert missing == 0


async def test_sparse_retriever_finds_exact_title(catalog):
    from sqlalchemy import select

    from app.db.models import Product
    from app.db.session import session_scope
    from app.rag.search import sparse_ids

    async with session_scope() as db:
        ids = await sparse_ids(db, "Kubernetes in Production")
        top = await db.scalar(select(Product.slug).where(Product.id == ids[0]))
    assert top == "kubernetes-in-production-foundations"


async def test_search_with_sparse_fuses_three_retrievers(catalog):
    from app.rag.search import search

    r = await search("Kubernetes in Production Foundations", top_k=5, sparse=True)
    assert r.products[0].slug == "kubernetes-in-production-foundations"
    assert "sparse" in r.timings_ms


async def test_search_without_sparse_skips_the_retriever(catalog):
    from app.rag.search import search

    r = await search("kafka streaming", top_k=3, sparse=False)
    assert "sparse" not in r.timings_ms


async def test_sparse_failure_degrades_to_the_other_retrievers(catalog, monkeypatch):
    import importlib

    s = importlib.import_module("app.rag.search")   # app.rag re-exports a `search` function

    async def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(s, "sparse_ids", boom)
    r = await s.search("kafka streaming", top_k=3, sparse=True)
    assert r.products
    assert r.path == "hybrid"
