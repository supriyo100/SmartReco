"""Learned sparse vectors (SPLADE, fastembed ONNX on CPU — no torch, no key).

`prithivida/Splade_PP_en_v1` maps text to weights over the 30,522-token BERT
vocabulary. Unlike `tsvector`, it *expands*: a passage about "jailbreaks" also
gets weight on "attack", "security", "prompt", so a paraphrased query can match
without sharing a literal word. Unlike a dense embedding, every dimension is a
real token, so exact names ("dbt", "Terraform") still match sharply.

Stored per chunk in a pgvector `sparsevec` column and scored by inner product.
Passages and queries go through the same model (SPLADE is symmetric).

Load failures are remembered for MODEL_RETRY_S, exactly like the dense
embedder, so an offline first run does not retry the download per request.
"""
from __future__ import annotations

import asyncio
import functools
import time

from app.config import settings

VOCAB_DIM = 30522            # BERT wordpiece vocabulary: the sparsevec dimension
MODEL_RETRY_S = 600
_model_failed_at: float | None = None


class SparseEncoderUnavailable(RuntimeError):
    """The SPLADE model failed to load recently; not retried yet."""


@functools.cache
def _model():
    from fastembed import SparseTextEmbedding

    return SparseTextEmbedding(model_name=settings.RAG_SPARSE_MODEL)


def _loaded_model():
    global _model_failed_at
    if _model_failed_at is not None and time.monotonic() - _model_failed_at < MODEL_RETRY_S:
        raise SparseEncoderUnavailable("sparse model unavailable (cached failure)")
    try:
        model = _model()
    except Exception:
        _model_failed_at = time.monotonic()
        raise
    _model_failed_at = None
    return model


def encode_sync(texts: list[str]) -> list[dict[int, float]]:
    """Text -> {token_id: weight}, token ids 0-based as the model emits them."""
    if not texts:
        return []
    out = []
    for emb in _loaded_model().embed(texts, batch_size=32):
        out.append({int(i): float(v) for i, v in zip(emb.indices, emb.values, strict=True)})
    return out


async def encode(texts: list[str]) -> list[dict[int, float]]:
    return await asyncio.to_thread(encode_sync, texts)


def sparse_literal(weights: dict[int, float]) -> str:
    """pgvector's sparsevec text form: `{i:v,...}/dim` with **1-based** indices."""
    body = ",".join(f"{i + 1}:{weights[i]:.6g}" for i in sorted(weights))
    return f"{{{body}}}/{VOCAB_DIM}"


def to_sparsevec(weights: dict[int, float]):
    """For ORM writes: the pgvector SparseVector value (0-based, like the model)."""
    from pgvector import SparseVector

    return SparseVector(weights, VOCAB_DIM)
