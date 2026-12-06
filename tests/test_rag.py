"""Hybrid RAG: Postgres full text + pgvector, fused by RRF, re-ranked by a
neural cross-encoder. These tests run the real local ONNX models (no key)."""
import pathlib
import shutil
import sys

import pytest

from app.rag.search import rrf, search

SYN = pathlib.Path("data/synthetic")
# A spread across categories, including two near-duplicates of the target topic
# (other LLM courses) so ranking has something to decide.
SUBSET = [
    "securing-llm-applications-essentials",
    "prompt-engineering-and-structured-outputs-essentials",
    "retrieval-augmented-generation-from-scratch-foundations",
    "production-llm-apis-and-gateways-for-beginners",
    "cloud-security-and-identity-essentials",
    "kubernetes-in-production-foundations",
    "sql-for-data-analysts-applied-projects",
    "time-series-forecasting-hands-on",
    "object-detection-with-yolo-for-beginners",
    "text-classification-with-transformers-for-beginners",
    "excel-for-business-analysis-essentials",
    "real-time-streaming-with-kafka-hands-on",
]


@pytest.fixture
async def catalog(tmp_path):
    from app.db.session import session_scope
    from app.rag.ingest import ingest

    for slug in SUBSET:
        shutil.copy(SYN / f"{slug}.json", tmp_path / f"{slug}.json")
    async with session_scope() as db:
        n = await ingest(db, tmp_path)
    assert n == len(SUBSET)
    return tmp_path


def test_rrf_orders_by_reciprocal_rank():
    assert rrf([[1, 2, 3], [3, 1]])[:2] == [1, 3]


async def test_ingest_writes_chunks_with_384d_embeddings(catalog):
    from sqlalchemy import func, select

    from app.db.models import Chunk
    from app.db.session import session_scope

    async with session_scope() as db:
        n = await db.scalar(select(func.count(Chunk.id)))
        dims = await db.scalar(select(func.vector_dims(Chunk.embedding)).limit(1))
    assert n > len(SUBSET)          # several chunks per course
    assert dims == 384


async def test_ingest_is_idempotent(catalog):
    from sqlalchemy import func, select

    from app.db.models import Chunk, Product
    from app.db.session import session_scope
    from app.rag.ingest import ingest

    async with session_scope() as db:
        before = await db.scalar(select(func.count(Chunk.id)))
        await ingest(db, catalog)
    async with session_scope() as db:
        assert await db.scalar(select(func.count(Chunk.id))) == before
        assert await db.scalar(select(func.count(Product.id))) == len(SUBSET)


@pytest.mark.parametrize("mode", ["fusion", "heuristic", "cross_encoder"])
async def test_hybrid_finds_exact_title(catalog, mode):
    r = await search("Kubernetes in Production Foundations", top_k=5, mode=mode)
    assert r.products[0].slug == "kubernetes-in-production-foundations"
    assert r.mode_used == mode


async def test_cross_encoder_beats_fusion_on_paraphrase(catalog):
    q = "how do I stop people tricking my chatbot into leaking private data"
    target = "securing-llm-applications-essentials"

    def rank(res):
        slugs = [p.slug for p in res.products]
        return slugs.index(target) if target in slugs else 99

    fused = await search(q, top_k=10, mode="fusion")
    ce = await search(q, top_k=10, mode="cross_encoder")
    assert rank(ce) == 0
    assert rank(ce) <= rank(fused)


async def test_search_degenerate_queries(catalog):
    for q in ["", "   ", "???", "the and of"]:
        r = await search(q, top_k=5)
        assert isinstance(r.products, list)


async def test_cross_encoder_falls_back_when_model_unavailable(catalog, monkeypatch):
    import app.rag.rerank as rr

    def boom():
        raise OSError("offline")

    monkeypatch.setattr(rr, "_load_cross_encoder", boom)
    monkeypatch.setattr(rr, "_ce_failed_at", None)      # restored after the test
    r = await search("python data pipelines", top_k=5, mode="cross_encoder")
    assert r.mode_used == "heuristic"
    assert r.products


async def test_max_price_is_a_hard_filter(catalog):
    r = await search("learn llm security", top_k=10, max_price=1000)
    assert all((p.price or 0) <= 1000 for p in r.products)


async def test_search_reports_stage_timings(catalog):
    r = await search("kafka streaming", top_k=3)
    assert {"lexical", "vector", "rerank"} <= set(r.timings_ms)


def test_passage_embeddings_are_memoised_per_process(monkeypatch):
    """Re-ingesting unchanged text (admin re-ingest, per-test catalog seeding)
    must not pay for the model again; new text still reaches the model."""
    from app.rag import embed

    embed._memo.clear()
    seen: list[str] = []

    class _Model:
        def embed(self, texts, batch_size=64):
            import numpy as np
            for t in texts:
                seen.append(t)
                yield np.full(3, float(len(t)))

    monkeypatch.setattr(embed, "_model", lambda: _Model())
    first = embed.embed_texts_sync(["alpha", "beta"])
    again = embed.embed_texts_sync(["beta", "alpha", "gamma"])
    assert seen == ["alpha", "beta", "gamma"]
    assert again == [first[1], first[0], [5.0, 5.0, 5.0]]


@pytest.mark.skipif(sys.platform != "win32", reason="Proactor loop is Windows-only")
def test_ingest_cli_runs_on_a_psycopg_compatible_loop(monkeypatch):
    """`python -m app.rag.ingest` on Windows: psycopg async cannot use the
    Proactor loop, so the selector policy must be in place before asyncio.run."""
    import asyncio

    import app.rag.ingest as ingest_mod

    seen = {}

    def fake_run(coro):
        seen["policy"] = type(asyncio.get_event_loop_policy()).__name__
        coro.close()

    monkeypatch.setattr(asyncio, "set_event_loop_policy", asyncio.set_event_loop_policy)
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    monkeypatch.setattr(ingest_mod.asyncio, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["ingest", "--catalog", "synthetic"])
    try:
        ingest_mod.main()
    finally:
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    assert seen["policy"] == "WindowsSelectorEventLoopPolicy"


async def test_missing_cross_encoder_warns_once_and_stops_retrying(catalog, monkeypatch, caplog):
    """Offline first run: one load attempt and one warning, not one per request."""
    import app.rag.rerank as rr

    attempts = []

    def boom():
        attempts.append(1)
        raise OSError("offline")

    monkeypatch.setattr(rr, "_load_cross_encoder", boom)
    monkeypatch.setattr(rr, "_ce_failed_at", None)
    with caplog.at_level("WARNING", logger="rag.rerank"):
        for _ in range(3):
            r = await search("python data pipelines", top_k=5, mode="cross_encoder")
            assert r.mode_used == "heuristic" and r.products
    assert len(attempts) == 1
    assert sum("cross-encoder unavailable" in m for m in caplog.messages) == 1


async def test_missing_embedder_is_not_retried_per_request(catalog, monkeypatch):
    import app.rag.embed as emb

    attempts = []

    def boom():
        attempts.append(1)
        raise OSError("offline")

    monkeypatch.setattr(emb, "_model", boom)
    monkeypatch.setattr(emb, "_model_failed_at", None)
    for _ in range(3):
        r = await search("kubernetes", top_k=5, mode="fusion")
        assert r.path == "lexical"
    assert len(attempts) == 1
