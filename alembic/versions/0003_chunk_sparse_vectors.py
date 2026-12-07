"""chunks.sparse: SPLADE learned-sparse vectors

Nullable: an existing index stays valid, and `python -m app.rag.ingest`
(including `--if-empty` at container start) backfills the column.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""
from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import SPARSEVEC

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("chunks", sa.Column("sparse", SPARSEVEC(30522), nullable=True))


def downgrade() -> None:
    op.drop_column("chunks", "sparse")
