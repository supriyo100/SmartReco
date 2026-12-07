"""Catalog ingest: course JSON → `products` rows + embedded `chunks`, in one
transaction per run.

    python -m app.rag.ingest                       # CATALOG from settings (synthetic)
    python -m app.rag.ingest --catalog original    # the 12 hackathon courses
    python -m app.rag.ingest --if-empty            # container start: only if no products
    python -m app.rag.ingest path/to/dir

Why one transaction. Products and their vectors live in the same Postgres, so a
course and its chunks are written or rolled back together. The Chroma-era design
needed an outbox table and a 30-second drain job to keep two stores converging;
with one store there is nothing to converge, and that whole mechanism is gone.

Idempotent: keyed on slug, with a content hash per product. An unchanged course
is skipped (no re-embedding); a changed one gets its chunks replaced.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import pathlib

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.chunker import build_chunks
from app.catalog.loader import as_product_row, catalog_dir, load_all, validate_graph
from app.db.models import Chunk, Product
from app.rag.embed import embed_texts
from app.rag.sparse import encode as encode_sparse
from app.rag.sparse import to_sparsevec

log = logging.getLogger("rag.ingest")

FIELDS = ("title", "slug", "description", "category", "level", "price", "tags",
          "prereq_ids", "related_ids", "instructor", "rating", "is_active")


def content_hash(row: dict) -> str:
    payload = json.dumps({k: row.get(k) for k in FIELDS}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def product_chunks(course: dict | None, product: Product) -> list[tuple[str, str]]:
    """(kind, text) pairs for one product. Curated courses use the chunker
    (overview, one chunk per objective, module groups, projects); products
    created in the admin form have only their row, so they get one chunk."""
    if course is not None:
        return [(c["metadata"]["chunk_type"], c["text"])
                for c in build_chunks(course, product_id=product.id)]
    tags = ", ".join(product.tags or []) if isinstance(product.tags, list) else ""
    return [("overview", f"{product.title}. {product.description or ''} Skills covered: {tags}.")]


async def reindex_product(db: AsyncSession, product: Product,
                          course: dict | None = None) -> int:
    """Replace one product's chunks. Inactive products keep no chunks, so a
    soft-deleted course stops being retrievable in the same transaction."""
    await db.execute(delete(Chunk).where(Chunk.product_id == product.id))
    if not product.is_active:
        return 0
    pieces = product_chunks(course, product)
    texts = [text for _, text in pieces]
    vectors = await embed_texts(texts)
    sparse = await _sparse_or_none(texts)
    db.add_all(Chunk(product_id=product.id, ord=i, kind=kind, text=text, embedding=vec,
                     sparse=sp)
               for i, ((kind, text), vec, sp) in enumerate(
                   zip(pieces, vectors, sparse, strict=True)))
    return len(pieces)


async def _sparse_or_none(texts: list[str]) -> list:
    """SPLADE vectors for `texts`, or all-None if the model is unavailable: a
    missing sparse model must not block ingest; backfill_sparse fills it later."""
    try:
        return [to_sparsevec(w) for w in await encode_sparse(texts)]
    except Exception as exc:
        log.warning("sparse encoder unavailable (%s); chunks stored without it", exc)
        return [None] * len(texts)


async def backfill_sparse(db: AsyncSession, batch: int = 256) -> int:
    """Fill `chunks.sparse` where it is NULL (an index built before SPLADE, or
    an ingest that ran while the model was unavailable). Returns rows filled."""
    filled = 0
    while True:
        rows = (await db.execute(select(Chunk).where(Chunk.sparse.is_(None))
                                 .order_by(Chunk.id).limit(batch))).scalars().all()
        if not rows:
            return filled
        values = await _sparse_or_none([c.text for c in rows])
        if values[0] is None:
            return filled
        for chunk, sp in zip(rows, values, strict=True):
            chunk.sparse = sp
        await db.flush()
        filled += len(rows)


async def ingest(db: AsyncSession, directory: pathlib.Path | str,
                 if_empty: bool = False) -> int:
    """Upsert every course in `directory`. Returns the number of courses."""
    if if_empty and await db.scalar(select(func.count(Product.id))):
        await backfill_sparse(db)
        return 0
    courses = load_all(str(directory))
    validate_graph(courses, prune_pending=True)
    for course in courses:
        row = as_product_row(course)
        row.pop("_mode", None)
        row["price"] = row.get("price") or 0.0
        row["rating"] = row.get("rating") or 0.0
        row["description"] = row.get("description") or ""
        digest = content_hash(row)
        product = await db.scalar(select(Product).where(Product.slug == row["slug"]))
        if product is not None and product.content_hash == digest:
            continue
        if product is None:
            product = Product(**row, content_hash=digest)
            db.add(product)
        else:
            for k, v in row.items():
                setattr(product, k, v)
            product.content_hash = digest
        await db.flush()
        await reindex_product(db, product, course)
    await backfill_sparse(db)
    return len(courses)


async def _main(args: argparse.Namespace) -> None:
    from app.db.session import session_scope

    directory = pathlib.Path(args.path) if args.path else catalog_dir(args.catalog)
    async with session_scope() as db:
        n = await ingest(db, directory, if_empty=args.if_empty)
        chunks = await db.scalar(select(func.count(Chunk.id)))
    print(f"ingested {n} courses from {directory} ({chunks} chunks in the index)")


def main() -> None:
    p = argparse.ArgumentParser(description="ingest a course catalog")
    p.add_argument("path", nargs="?", help="directory of course JSON files")
    p.add_argument("--catalog", default=None, help="synthetic | original")
    p.add_argument("--if-empty", action="store_true")
    from app.db.session import use_psycopg_compatible_loop

    use_psycopg_compatible_loop()
    asyncio.run(_main(p.parse_args()))


if __name__ == "__main__":
    main()
