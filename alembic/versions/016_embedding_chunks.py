"""Allow several embeddings per record, one for each piece of its text.

Revision ID: 016_embedding_chunks
Revises: 015_validation_status_default
Create Date: 2026-12-27

Migration 002 made record_id unique, so a record could hold one embedding. Rows
are now unique per record and piece number. Existing rows become piece 0 and are
not rewritten or embedded again. The column default lets a worker that has not
been updated yet keep inserting.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "016_embedding_chunks"
down_revision = "015_validation_status_default"
branch_labels = None
depends_on = None

TABLE = "content_embeddings"
ONE_PER_RECORD = "content_embeddings_record_id_key"  # the name PostgreSQL gave it in 002
ONE_PER_PIECE = "uq_content_embeddings_record_chunk"


def upgrade() -> None:
    op.add_column(
        TABLE, sa.Column("chunk_index", sa.Integer(), nullable=False, server_default=sa.text("0"))
    )
    op.create_unique_constraint(ONE_PER_PIECE, TABLE, ["record_id", "chunk_index"])
    op.drop_constraint(ONE_PER_RECORD, TABLE, type_="unique")


def downgrade() -> None:
    """Keep piece 0 of every record, which is what the older code would have indexed.

    The other pieces are deleted. They can only come back by embedding the
    documents again.
    """
    op.execute("DELETE FROM content_embeddings WHERE chunk_index > 0")
    op.create_unique_constraint(ONE_PER_RECORD, TABLE, ["record_id"])
    op.drop_constraint(ONE_PER_PIECE, TABLE, type_="unique")
    op.drop_column(TABLE, "chunk_index")
