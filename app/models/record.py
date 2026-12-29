from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base

# How much of a document's text a record keeps. The rest is only in the search index.
RAW_TEXT_CHARS = 5000


class ExtractedRecord(Base):
    __tablename__ = "extracted_records"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("extraction_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id"),
        nullable=False,
    )
    document_type: Mapped[str] = mapped_column(String(50), nullable=False)
    extracted_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(20), default="pending_review")
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    corrected_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reviewer_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        CheckConstraint(
            "validation_status IN ('pending_review','claimed','approved','corrected','passed','failed')",
            name="ck_extracted_records_validation_status_domain",
        ),
        # One logical extraction record per job: redelivery can never create a
        # second record even if the idempotency guard is bypassed.
        Index("uq_extracted_records_job_id", "job_id", unique=True),
        Index("idx_records_type", "document_type"),
        Index(
            "idx_records_review",
            "needs_review",
            postgresql_where=text("needs_review = true"),
        ),
        Index("idx_records_confidence", "confidence_score"),
        Index("idx_records_data", "extracted_data", postgresql_using="gin"),
        Index(
            "idx_records_status_review_created",
            "validation_status",
            "needs_review",
            "created_at",
        ),
        Index("idx_records_reviewer_reviewed_at", "reviewed_by", "reviewed_at"),
    )
