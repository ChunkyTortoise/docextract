"""Nearest records to a query vector. A record has one stored row per piece of its text."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.models.embedding import DocumentEmbedding
from app.models.record import ExtractedRecord

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

# Rows read from the vector index for each record wanted.
ROWS_PER_RECORD = 4


async def nearest_records(
    db: AsyncSession,
    query_vector: list[float],
    limit: int,
    doc_ids: list[str] | None = None,
) -> list[tuple[ExtractedRecord, DocumentEmbedding, float]]:
    """The *limit* nearest records, each once, with its nearest piece and the distance.

    The first query can use the vector index. It is not enough when a few long documents
    fill its rows, because the index returns a limited number of them (hnsw.ef_search, 40 by
    default). Then, and when *doc_ids* narrows the search, a second query compares every
    piece in scope.
    """
    distance = DocumentEmbedding.embedding.cosine_distance(query_vector).label("distance")
    # Migration 006 left the vector of older rows empty.
    has_vector = DocumentEmbedding.embedding.is_not(None)

    if doc_ids is None:
        nearest = await db.execute(
            select(ExtractedRecord, DocumentEmbedding, distance)
            .join(DocumentEmbedding, DocumentEmbedding.record_id == ExtractedRecord.id)
            .where(has_vector)
            .order_by(distance)
            .limit(limit * ROWS_PER_RECORD)
        )
        best: dict[Any, tuple[ExtractedRecord, DocumentEmbedding, float]] = {}
        for record, embedding, row_distance in nearest.all():
            best.setdefault(record.id, (record, embedding, row_distance))
        if not best or len(best) >= limit:
            return list(best.values())[:limit]

    pieces = select(DocumentEmbedding.id, distance).where(has_vector)
    if doc_ids is not None:
        pieces = pieces.join(
            ExtractedRecord, ExtractedRecord.id == DocumentEmbedding.record_id
        ).where(ExtractedRecord.document_id.in_([uuid.UUID(d) for d in doc_ids]))
    nearest_piece = (
        pieces.distinct(DocumentEmbedding.record_id)
        .order_by(DocumentEmbedding.record_id, distance)
        .subquery()
    )
    exact = await db.execute(
        select(ExtractedRecord, DocumentEmbedding, nearest_piece.c.distance)
        .join(DocumentEmbedding, DocumentEmbedding.record_id == ExtractedRecord.id)
        .join(nearest_piece, nearest_piece.c.id == DocumentEmbedding.id)
        .order_by(nearest_piece.c.distance)
        .limit(limit)
    )
    return [(record, embedding, row_distance) for record, embedding, row_distance in exact.all()]
