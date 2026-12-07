"""Hybrid retrieval: Postgres full text + pgvector (+ optional SPLADE), fused by
RRF, then re-ranked.

    query ─┬─ lexical  products.search_tsv @@ to_tsquery      → top 30 ─┐
           ├─ vector   chunks.embedding <=> embed(query)      → top 30 ─┼─ RRF(k=60)
           └─ sparse   chunks.sparse <#> splade(query)        → top 30 ─┘
               (only when RAG_SPARSE / sparse=True)
                → top 20 (filters: active, max_price) → rerank → top_k

Full text and dense fail differently: full text nails exact names
("Kubernetes", "dbt") that embeddings blur, embeddings catch paraphrase ("stop
my chatbot leaking data") that shares no word with the course. SPLADE sits
between: learned term weights with vocabulary expansion. On the golden set it
adds +0.005 nDCG@5 / +0.017 MRR over two-way hybrid for +31 ms p50 — within
noise for 44 queries — so it is off by default. RRF fuses *ranks*, so no score
calibration between retrievers is needed.

Grounding starts here: every id this returns came from the `products` table.
Callers (the chat agent, the recommendation pipeline) may only name courses
that came back from this function.

Degradation is ordered and visible. If embedding or SPLADE fails the remaining
retrievers still answer; if the cross-encoder cannot load the heuristic re-ranker runs; the
result says which path actually ran.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Product

log = logging.getLogger("rag.search")

RRF_K = 60          # standard damping: rank 1 -> 1/61, rank 10 -> 1/70
CANDIDATES = 30     # per retriever, before fusion
RERANK_POOL = 20    # fused candidates handed to the re-ranker

_STOPWORDS = {
    "what", "which", "who", "how", "why", "when", "where", "is", "are", "the",
    "a", "an", "and", "or", "of", "for", "to", "in", "on", "with", "about",
    "should", "would", "could", "can", "do", "does", "i", "me", "my", "you",
    "your", "best", "good", "any", "some", "please", "tell", "show", "help",
    "want", "need", "looking", "course", "courses", "recommend", "suggest",
}


@dataclass
class SearchResult:
    products: list[Product]
    scores: list[float]
    mode_used: str
    path: str = "none"                       # hybrid | lexical | vector | none
    timings_ms: dict[str, float] = field(default_factory=dict)


def or_tsquery(raw: str) -> str:
    """Free text -> safe OR-tsquery (`tok | tok`). Tokens are reduced to `\\w+`
    runs, so user input can never be read as tsquery operators. OR, not AND:
    a chat message is a sentence, and requiring every word returns nothing."""
    tokens = [t for t in re.findall(r"\w+", (raw or "").lower())
              if len(t) > 2 and t not in _STOPWORDS]
    return " | ".join(dict.fromkeys(tokens[:16]))


async def lexical_ids(db: AsyncSession, q: str, limit: int = CANDIDATES) -> list[int]:
    tsq = or_tsquery(q)
    if not tsq:
        return []
    rows = await db.execute(text(
        "SELECT id FROM products "
        "WHERE is_active AND search_tsv @@ to_tsquery('english', :q) "
        "ORDER BY ts_rank_cd(search_tsv, to_tsquery('english', :q)) DESC LIMIT :n"),
        {"q": tsq, "n": limit})
    return list(rows.scalars().all())


async def vector_ids(db: AsyncSession, q: str, limit: int = CANDIDATES) -> list[int]:
    """Nearest chunks, deduplicated to their course. A course has several
    chunks (overview, objectives, module groups), so its best chunk represents
    it — one well-chunked course must not fill the whole candidate list."""
    if not (q or "").strip():
        return []
    from app.rag.embed import embed_query

    vec = await embed_query(q)
    rows = await db.execute(text(
        "SELECT product_id FROM ("
        "  SELECT c.product_id, min(c.embedding <=> CAST(:v AS vector)) AS d"
        "  FROM chunks c JOIN products p ON p.id = c.product_id AND p.is_active"
        "  GROUP BY c.product_id) best "
        "ORDER BY d LIMIT :n"),
        {"v": str(vec), "n": limit})
    return list(rows.scalars().all())


async def sparse_ids(db: AsyncSession, q: str, limit: int = CANDIDATES) -> list[int]:
    """SPLADE: best chunk per course by inner product of learned sparse
    vectors (`<#>` is the *negative* inner product, so ascending = best)."""
    if not (q or "").strip():
        return []
    from app.rag.sparse import encode, sparse_literal

    weights = (await encode([q]))[0]
    if not weights:
        return []
    rows = await db.execute(text(
        "SELECT product_id FROM ("
        "  SELECT c.product_id, min(c.sparse <#> CAST(:v AS sparsevec)) AS d"
        "  FROM chunks c JOIN products p ON p.id = c.product_id AND p.is_active"
        "  WHERE c.sparse IS NOT NULL"
        "  GROUP BY c.product_id) best "
        "WHERE d < 0 ORDER BY d LIMIT :n"),
        {"v": sparse_literal(weights), "n": limit})
    return list(rows.scalars().all())


def rrf(lists: list[list[int]], k: int = RRF_K) -> list[int]:
    scores: dict[int, float] = {}
    for ranked in lists:
        for rank, pid in enumerate(ranked, start=1):
            scores[pid] = scores.get(pid, 0.0) + 1.0 / (k + rank)
    return [pid for pid, _ in sorted(scores.items(), key=lambda kv: -kv[1])]


async def _search(db: AsyncSession, q: str, top_k: int, mode: str | None,
                  max_price: float | None, rerank_query: str | None,
                  profile_terms: set[str] | None, level: str | None,
                  sparse: bool) -> SearchResult:
    from app.rag.rerank import rerank

    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    lex = await lexical_ids(db, q)
    timings["lexical"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    try:
        vec = await vector_ids(db, q)
    except Exception as exc:                      # model or index unavailable
        log.warning("vector search unavailable (%s); lexical only", exc)
        vec = []
    timings["vector"] = (time.perf_counter() - t0) * 1000

    spl: list[int] = []
    if sparse:
        t0 = time.perf_counter()
        try:
            spl = await sparse_ids(db, q)
        except Exception as exc:                  # SPLADE model unavailable
            log.warning("sparse search unavailable (%s); skipped", exc)
        timings["sparse"] = (time.perf_counter() - t0) * 1000

    hits = {name: ids for name, ids in (("lexical", lex), ("vector", vec), ("sparse", spl))
            if ids}
    path = "hybrid" if len(hits) > 1 else next(iter(hits), "none")
    ordered = rrf(list(hits.values()))[:RERANK_POOL]
    found: list[Product] = []
    if ordered:
        stmt = select(Product).where(Product.id.in_(ordered), Product.is_active.is_(True))
        if max_price is not None:
            stmt = stmt.where(Product.price <= max_price)
        found = list((await db.execute(stmt)).scalars().all())
        pos = {pid: i for i, pid in enumerate(ordered)}
        found.sort(key=lambda p: pos.get(p.id, 1 << 30))

    t0 = time.perf_counter()
    products, scores, used = await rerank(rerank_query or q, found, top_k,
                                          profile_terms=profile_terms, level=level, mode=mode)
    timings["rerank"] = (time.perf_counter() - t0) * 1000
    _record_metrics(used, timings)
    return SearchResult(products, scores, used, path, timings)


def _record_metrics(mode: str, timings: dict[str, float]) -> None:
    try:
        from app.observability import RERANK_LATENCY
    except ImportError:                           # metrics arrive with Task 11
        return
    RERANK_LATENCY.labels(mode=mode).observe(timings.get("rerank", 0.0) / 1000)


async def search(q: str, top_k: int = 5, mode: str | None = None, *,
                 db: AsyncSession | None = None, max_price: float | None = None,
                 rerank_query: str | None = None, profile_terms: set[str] | None = None,
                 level: str | None = None, sparse: bool | None = None) -> SearchResult:
    """The one retrieval entry point. Pass `db` from a request (Depends(get_db));
    background callers may omit it and a short-lived session is opened.
    `sparse` adds the SPLADE retriever to the fusion (default: settings.RAG_SPARSE)."""
    from app.config import settings

    q = (q or "").strip()
    sparse = settings.RAG_SPARSE if sparse is None else sparse
    if db is not None:
        return await _search(db, q, top_k, mode, max_price, rerank_query, profile_terms, level,
                             sparse)
    from app.db.session import session_scope

    async with session_scope() as s:
        return await _search(s, q, top_k, mode, max_price, rerank_query, profile_terms, level,
                             sparse)


async def popular(top_k: int = 5, db: AsyncSession | None = None) -> list[Product]:
    """Highest-rated active courses: the labelled fallback when retrieval finds
    nothing, so an answer can still ground any course it names in real rows."""
    stmt = (select(Product).where(Product.is_active.is_(True))
            .order_by(Product.rating.desc(), Product.id).limit(top_k))
    if db is not None:
        return list((await db.execute(stmt)).scalars().all())
    from app.db.session import session_scope

    async with session_scope() as s:
        return list((await s.execute(stmt)).scalars().all())
