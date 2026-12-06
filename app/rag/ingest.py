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
import pathlib

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.chunker import build_chunks
from app.catalog.loader import as_product_row, catalog_dir, load_all, validate_graph
from app.db.models import Chunk, Product
from app.rag.embed import embed_texts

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
    vectors = await embed_texts([text for _, text in pieces])
    db.add_all(Chunk(product_id=product.id, ord=i, kind=kind, text=text, embedding=vec)
               for i, ((kind, text), vec) in enumerate(zip(pieces, vectors, strict=True)))
    return len(pieces)


async def ingest(db: AsyncSession, directory: pathlib.Path | str,
                 if_empty: bool = False) -> int:
    """Upsert every course in `directory`. Returns the number of courses."""
    if if_empty and await db.scalar(select(func.count(Product.id))):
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
