"""Local text embeddings (fastembed, ONNX on CPU — no torch, no API key).

`BAAI/bge-small-en-v1.5`, 384 dimensions. bge is asymmetric: queries carry an
instruction prefix that passages do not. Getting that wrong is a silent
relevance loss, not an error, so the two entry points are separate functions.

The model loads lazily on first use and is cached for the process. Embedding is
CPU-bound, so it runs in a worker thread to keep the event loop responsive.

    python -m app.rag.embed --warm      # download both models (Docker build step)
"""
from __future__ import annotations

import asyncio
import functools
import sys

from app.config import settings

QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


@functools.cache
def _model():
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=settings.RAG_EMBED_MODEL)


# Process-level memo keyed on the exact text. Embeddings are a pure function of
# (model, text), so re-ingesting unchanged chunks costs a dict lookup instead of
# a model pass. Bounded: past the cap it is cleared rather than evicting by LRU,
# which is enough for a catalog of a few thousand chunks.
_memo: dict[str, list[float]] = {}
_MEMO_MAX = 20_000


def embed_texts_sync(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    missing = list(dict.fromkeys(t for t in texts if t not in _memo))
    if missing:
        if len(_memo) + len(missing) > _MEMO_MAX:
            _memo.clear()
        for text, vec in zip(missing, _model().embed(missing, batch_size=64), strict=True):
            _memo[text] = vec.tolist()
    return [_memo[t] for t in texts]


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Passages (course chunks)."""
    return await asyncio.to_thread(embed_texts_sync, texts)


async def embed_query(text: str) -> list[float]:
    """A search query, with bge's query instruction."""
    return (await asyncio.to_thread(embed_texts_sync, [QUERY_PREFIX + text]))[0]


def warm() -> None:
    """Load (and download, if needed) the embedding and re-ranking models."""
    from app.rag.rerank import _load_cross_encoder

    embed_texts_sync(["warm-up"])
    list(_load_cross_encoder().rerank("warm-up", ["warm-up"]))


if __name__ == "__main__":
    if "--warm" in sys.argv:
        warm()
        print(f"models ready: {settings.RAG_EMBED_MODEL}, {settings.RERANK_MODEL}")
