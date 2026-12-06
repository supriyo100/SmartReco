"""Retrieval-augmented generation: ingest, hybrid search, re-ranking.

`retrieve()` is the caller-facing shape the chat agent, its tools and the
recommendation pipeline use: (products, path-label). `search()` returns the
full `SearchResult` with scores and per-stage timings.
"""
from __future__ import annotations

from app.db.models import Product
from app.rag.search import SearchResult, popular, search

__all__ = ["SearchResult", "fallback_catalog", "retrieve", "search"]


async def retrieve(query: str, top_k: int = 6, max_price: float | None = None, *,
                   rerank_query: str | None = None, profile_terms: set[str] | None = None,
                   level: str | None = None,
                   rerank_mode: str | None = None) -> tuple[list[Product], str]:
    """Hybrid retrieve + re-rank. Returns (products, "path+reranker")."""
    if not (query or "").strip():
        return [], "empty"
    r = await search(query, top_k, rerank_mode, max_price=max_price,
                     rerank_query=rerank_query, profile_terms=profile_terms, level=level)
    label = r.path if r.mode_used == "fusion" else f"{r.path}+{r.mode_used}"
    return r.products, label


async def fallback_catalog(top_k: int = 6) -> list[Product]:
    return await popular(top_k)
