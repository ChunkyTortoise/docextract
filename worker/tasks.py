"""ARQ worker task: orchestrates the full document processing pipeline."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import redis.asyncio as aioredis
import structlog
from arq import Retry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.database import AsyncSessionLocal
from app.models.record import RAW_TEXT_CHARS
from app.schemas.events import JOB_STATUS_PROGRESS, JobStatus
from app.services.job_lock import JobLock
from app.services.parse_runner import run_parse_subprocess

logger = structlog.get_logger(__name__)

# Error classification
TRANSIENT_ERRORS = (httpx.TimeoutException, ConnectionError, OSError)
EXTRACTION_MAX_TRIES = 3
# Kept free at the end of a job to send the last embedding request and store the record.
SECONDS_TO_FINISH = 30
# Extraction ends here, as a part of the job's time limit, so the record can still be stored. A job
# that its limit stops stores nothing, and recover_stale_jobs runs it, and pays for it, again.
EXTRACTION_SHARE = 0.8
# A worker leaves a job in one of these states alone.
FINISHED_STATUSES = (
    JobStatus.COMPLETED.value,
    JobStatus.NEEDS_REVIEW.value,
    JobStatus.CANCELLED.value,
)


class _JobStoppedError(Exception):
    """The job was cancelled, or finished by another delivery, while this one ran."""

    def __init__(self, job: Any) -> None:
        super().__init__(f"Job {job.id} is already {job.status}")
        self.job = job


class _NoJobLockError(Exception):
    """This delivery could not get the job's lock, so it did not touch the job."""


def _page_cut_notes(metadata: dict[str, Any]) -> list[str]:
    """Say how many pages the parser read, when that is not all of them."""
    if not metadata.get("truncated"):
        return []
    read, total = metadata.get("page_count"), metadata.get("total_pages_in_pdf")
    return [f"Only the first {read} of {total} pages were read, so later values may be missing"]


async def process_document(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Full document processing pipeline.

    Pipeline steps:
    1. Load job from DB
    2. Download file from storage
    3. Detect MIME type
    4. Ingest (extract text)
    5. Classify document type
    6. Claude extraction (two-pass)
    7. Validate business rules
    8. Store validation errors
    9. Embed the text in pieces
    10. Store record to DB
    11. Update job -> COMPLETED or NEEDS_REVIEW
    12. Schedule webhook delivery as a deferred ARQ job

    Each stage is committed on its own, so no transaction is open during a model call.
    JobLock, not the job row, keeps a second delivery and a delete out for the whole run.

    Returns dict with status and record_id on success.
    """
    redis: aioredis.Redis = ctx["redis"]
    span = _start_task_span(job_id)
    start = time.monotonic()

    async with AsyncSessionLocal() as db:
        lock = JobLock(db, job_id)
        try:
            try:
                await lock.acquire()
            except Exception as e:
                raise _NoJobLockError from e
            result = await _process(db, redis, job_id, start)
            _finish_task_span(span, start, status=result.get("status", "completed"), result=result)
            return result
        except _JobStoppedError as stopped:
            logger.info("Stopped processing: %s", stopped)
            result = await _finished_result(db, stopped.job)
            if stopped.job.status == JobStatus.CANCELLED.value:
                result["status"] = JobStatus.CANCELLED.value
            _finish_task_span(span, start, status=result["status"], result=result)
            return result
        except _NoJobLockError as e:
            # Another worker may be running this job, so its status is not ours to change. If none
            # is, the job stays as it was and recover_stale_jobs finds it.
            cause = e.__cause__ or e
            attempt = ctx.get("job_try", 1)
            logger.warning("No lock for job %s on try %s: %r", job_id, attempt, cause)
            if attempt < EXTRACTION_MAX_TRIES:
                _finish_task_span(span, start, status="retrying", error=str(cause))
                raise Retry(defer=attempt) from cause
            _finish_task_span(span, start, status="no_lock", error=str(cause))
            raise cause from None
        except tuple(TRANSIENT_ERRORS) as e:
            logger.warning("Transient error processing job %s: %s", job_id, e)
            attempt = ctx.get("job_try", 1)
            if attempt < EXTRACTION_MAX_TRIES:
                _finish_task_span(span, start, status="retrying", error=str(e))
                raise Retry(defer=attempt) from e
            try:
                await _fail_job(db, redis, job_id, str(e))
            except Exception as reporting_error:
                logger.error(
                    "Failed to report exhausted job %s: %s", job_id, reporting_error, exc_info=True
                )
            _finish_task_span(span, start, status="transient_error", error=str(e))
            raise
        except Exception as e:
            logger.error("Permanent error processing job %s: %s", job_id, e, exc_info=True)
            await _fail_job(db, redis, job_id, str(e))
            _finish_task_span(span, start, status="failed", error=str(e))
            return {"status": "failed", "error": str(e)}
        finally:
            await lock.release()


def _start_task_span(job_id: str) -> Any:
    """Open a Langfuse span for the whole pipeline run. None when disabled; never raises."""
    try:
        from app.observability import get_langfuse, langfuse_trace

        if get_langfuse() is None:
            return None
        return langfuse_trace(
            "process_document",
            session_id=job_id,
            input={"job_id": job_id},
        )
    except Exception:
        return None


def _finish_task_span(
    span: Any,
    start: float,
    *,
    status: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Record task outcome + latency on the span, end it, and flush. Never raises."""
    if span is None:
        return
    try:
        from app.observability import langfuse_end, langfuse_flush

        output: dict[str, Any] = {
            "status": status,
            "latency_ms": int((time.monotonic() - start) * 1000),
        }
        if result:
            output["record_id"] = result.get("record_id")
            output["document_type"] = result.get("document_type")
        if error:
            output["error"] = error[:500]
        try:
            span.update(output=output)
        except Exception:
            pass
        langfuse_end(span)
        langfuse_flush()
    except Exception:
        pass  # Tracing must never break the main flow


async def _process(
    db: AsyncSession, redis: aioredis.Redis, job_id: str, start: float | None = None
) -> dict[str, Any]:
    from app.dependencies import get_storage
    from app.models.audit_log import AuditLog
    from app.models.document import Document
    from app.models.embedding import DocumentEmbedding
    from app.models.job import ExtractionJob
    from app.models.record import ExtractedRecord
    from app.models.validation_error import ValidationError as ValidationErrorModel
    from app.schemas.document_types import DOCUMENT_TYPE_MAP
    from app.services.chunker import index_spans, title_for_index
    from app.services.classifier import classify
    from app.services.claude_extractor import extract
    from app.services.embedder import embed_batch, format_piece
    from app.services.ingestion import UnsupportedMimeType
    from app.services.pii_sanitizer import redact_pii
    from app.services.source_check import check_source
    from app.services.validator import ErrorSeverity, ValidationResult, validate
    from app.services.validator import ValidationError as RuleError
    from app.services.webhook_sender import RETRY_DELAYS
    from app.utils.mime import detect_mime_type
    from worker.events import publish_event

    # Lock before checking status so that a cancel or a last commit in progress is seen.
    job_result = await db.execute(
        select(ExtractionJob).where(ExtractionJob.id == job_id).with_for_update()
    )
    job = job_result.scalar_one_or_none()
    if not job:
        raise ValueError(f"Job {job_id} not found")

    # Idempotency guard: a re-delivered job that already reached a terminal
    # state is not reprocessed — one logical extraction record per job.
    if job.status in FINISHED_STATUSES:
        return await _finished_result(db, job)

    # Load document
    doc_result = await db.execute(select(Document).where(Document.id == job.document_id))
    doc = doc_result.scalar_one()

    # Update -> PREPROCESSING
    await _update_job_status(db, redis, job, JobStatus.PREPROCESSING)
    # Kept here because each stage reads the row again, and SQLite returns times without a zone.
    started_at = job.started_at

    # 2. Download file
    storage = await get_storage()
    file_bytes = await storage.download(doc.stored_path)

    # 3. Detect MIME type
    mime_type = detect_mime_type(file_bytes) or doc.mime_type

    # 4. Ingest -> EXTRACTING_TEXT. Parsing is blocking (fitz/cv2/tesseract),
    # so it runs in a thread with an explicit wall-clock budget (lane B B8).
    await _update_job_status(db, redis, job, JobStatus.EXTRACTING_TEXT)
    try:
        deadline = time.monotonic() + settings.parser_time_budget_seconds
        extracted = await asyncio.wait_for(
            asyncio.to_thread(
                run_parse_subprocess,
                file_bytes,
                mime_type,
                doc.original_filename,
                deadline,
            ),
            timeout=settings.parser_time_budget_seconds,
        )
    except UnsupportedMimeType as e:
        raise ValueError(str(e))  # Permanent error
    except TimeoutError as e:
        raise ValueError(
            f"Parsing exceeded the {settings.parser_time_budget_seconds}s time budget"
        ) from e
    # PostgreSQL refuses a NUL character in text and JSON, and the insert comes after the
    # model calls.
    extracted.text = _without_nul(extracted.text)
    extracted.tables = _without_nul(extracted.tables)

    # 5. Classify -> CLASSIFYING, unless the uploader already chose a type
    await _update_job_status(db, redis, job, JobStatus.CLASSIFYING)
    chosen_type = job.document_type_override
    # A blank document is still classified, so it ends as unknown and in review.
    if chosen_type and chosen_type in DOCUMENT_TYPE_MAP and _has_text(extracted.text):
        doc_type = chosen_type
    else:
        classification = await classify(extracted.text, db=db)
        if classification.error is not None:
            # No model read the document, so this is an outage or a bad setting, not a review case.
            raise classification.error
        doc_type = classification.doc_type

    # 6. Extract with Claude -> EXTRACTING_DATA
    await _update_job_status(db, redis, job, JobStatus.EXTRACTING_DATA)
    schema_class = DOCUMENT_TYPE_MAP.get(doc_type)

    # For multi-page PDFs, emit per-page streaming events
    if extracted.page_count > 5:
        await _emit_page_events(redis, job_id, extracted.text, extracted.page_count)

    started = time.monotonic() if start is None else start
    extraction_result = await extract(
        extracted.text,
        doc_type,
        schema_class,
        db=db,
        deadline=started + settings.job_timeout_seconds * EXTRACTION_SHARE,
    )

    # Merge structured tables from ingestion into extraction result
    if extracted.tables:
        extraction_result.data["tables"] = extracted.tables
    # A page the parser could not read is as much a cut as text past the model's limit.
    extraction_result.cut_notes.extend(extracted.metadata.get("unread_notes", []))

    # 7. Validate -> VALIDATING
    await _update_job_status(db, redis, job, JobStatus.VALIDATING)
    extraction_validation_errors: list[str] = []
    if extraction_result.schema_valid:
        validation_result = validate(
            doc_type,
            extraction_result.data,
            extraction_result.confidence,
            text=extracted.text,
        )
    else:
        # The rules read typed values, and output that fails the schema has no known types.
        # It is stored as it came back, for a person to check.
        validation_result = ValidationResult(
            is_valid=False, needs_review=True, confidence=extraction_result.confidence
        )
        extraction_validation_errors = extraction_result.validation_errors or [
            "Extraction output failed schema validation"
        ]
    if extraction_result.schema_valid:
        # A header value printed nowhere in the text was made up, worked out or misread.
        problems = check_source(extraction_result.data, extracted.text).problems
        if problems:
            validation_result.errors.extend(RuleError(p.field, p.rule, p.message) for p in problems)
            validation_result.is_valid = False
            validation_result.needs_review = True
    cut_notes = [*_page_cut_notes(extracted.metadata), *extraction_result.cut_notes]
    correction_notes = [
        note
        for note in extraction_result.review_notes
        if note not in extraction_result.cut_notes and note not in extraction_result.amount_notes
    ]
    amount_notes = extraction_result.amount_notes
    if cut_notes or correction_notes or amount_notes:
        validation_result.needs_review = True

    # 7b. Guardrails — PII detection + hallucination grounding
    guardrail_result = None
    if settings.guardrails_enabled:
        from app.services.guardrails import run_guardrails

        guardrail_result = run_guardrails(
            extraction_result.data,
            source_text=extracted.text,
        )
        if guardrail_result.pii_detected:
            validation_result.needs_review = True
            logger.info(
                "PII detected in job %s: %d matches — flagging for review",
                job_id,
                len(guardrail_result.pii_detected),
            )

    # 8. Embed -> EMBEDDING
    await _update_job_status(db, redis, job, JobStatus.EMBEDDING)
    # Redact the whole text before it is cut anywhere: half a number is not recognized.
    stored_text = extracted.text
    if settings.pii_redaction_enabled:
        stored_text = redact_pii(stored_text)
    spans = index_spans(stored_text)
    index_note = None
    if len(spans) > settings.embedding_max_chunks:
        spans = spans[: settings.embedding_max_chunks]
        index_note = (
            f"Vector search covers the first {spans[-1][1]:,} of {len(stored_text):,} characters"
        )
        logger.warning("Job %s: %s", job_id, index_note)
    chunks = [stored_text[start:end] for start, end in spans]
    # A job cut off by its timeout is not marked failed: it is run, and paid for, again later.
    # So a wait for the rate limit has to end while there is time left.
    deadline = started + settings.job_timeout_seconds - SECONDS_TO_FINISH
    # Only the embedded text has the title. The rows keep the plain piece.
    title = title_for_index(stored_text)
    inputs = [format_piece(title, chunk) for chunk in chunks]
    vectors = await embed_batch(inputs, db=db, deadline=deadline)

    # 9. Store record. The row stays locked from here to the commit, so a cancel comes either
    # before the record exists or after the job has finished.
    await _lock_active_job(db, job)
    if index_note:
        job.stage_detail = index_note
    record_id = str(uuid.uuid4())

    # Build review reason — may include guardrail findings
    review_reason = None
    if validation_result.needs_review:
        reasons: list[str] = []
        if schema_class is None:
            reasons.append("Document type not recognized, so no fields were extracted")
        elif extraction_validation_errors:
            reasons.append("Extraction output failed schema validation")
        reasons.extend(cut_notes)
        reasons.extend(correction_notes)
        reasons.extend(amount_notes)
        reasons.extend(
            e.message for e in validation_result.errors if e.severity == ErrorSeverity.ERROR
        )
        if guardrail_result and guardrail_result.pii_detected:
            pii_types = {m.pattern_type for m in guardrail_result.pii_detected}
            reasons.append(f"PII detected: {', '.join(sorted(pii_types))}")
        reasons.append("Auto-queued due to validation/review triggers")
        review_reason = "; ".join(reasons)

    # Attach guardrail metadata to extracted_data under _guardrails key
    record_data = dict(extraction_result.data)
    if guardrail_result:
        record_data["_guardrails"] = {
            "passed": guardrail_result.passed,
            "pii_detected": [
                {
                    "type": m.pattern_type,
                    "field": m.field_path,
                    "redacted": m.redacted,
                }
                for m in guardrail_result.pii_detected
            ],
            "grounding": [
                {
                    "field": g.field,
                    "status": g.status,
                    "reason": g.reason,
                }
                for g in guardrail_result.grounding
            ],
        }

    if settings.pii_redaction_enabled:
        record_data = redact_pii(record_data)

    record = ExtractedRecord(
        id=record_id,
        job_id=job.id,
        document_id=job.document_id,
        document_type=doc_type,
        extracted_data=record_data,
        raw_text=stored_text[:RAW_TEXT_CHARS],
        confidence_score=extraction_result.confidence,
        needs_review=validation_result.needs_review,
        validation_status=(
            "pending_review"
            if validation_result.needs_review
            else ("failed" if not validation_result.is_valid else "passed")
        ),
        review_reason=review_reason,
    )
    db.add(record)
    await db.flush()

    db.add(
        AuditLog(
            entity_type="record",
            entity_id=record.id,
            action="record.created",
            actor="worker",
            old_data=None,
            new_data={
                "validation_status": record.validation_status,
                "needs_review": record.needs_review,
                "confidence_score": record.confidence_score,
            },
            metadata_={"job_id": str(job.id), "document_type": doc_type},
        )
    )

    # Store validation errors
    for err in validation_result.errors:
        db.add(
            ValidationErrorModel(
                id=str(uuid.uuid4()),
                record_id=record.id,
                field_name=err.field_path,
                rule_name=err.error_type,
                message=err.message,
                severity=err.severity.value.lower(),
            )
        )

    for rule_name, messages in (
        (
            "DOCUMENT_TYPE_UNKNOWN" if schema_class is None else "SCHEMA_VALIDATION_FAILED",
            extraction_validation_errors,
        ),
        ("DOCUMENT_CUT", cut_notes),
        ("CORRECTION_NOT_APPLIED", correction_notes),
        ("AMOUNT_CORRECTED", amount_notes),
    ):
        for message in messages:
            db.add(
                ValidationErrorModel(
                    id=str(uuid.uuid4()),
                    record_id=record.id,
                    field_name="extraction_output",
                    rule_name=rule_name,
                    message=message,
                    severity="error",
                )
            )

    # Store embeddings
    for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
        db.add(
            DocumentEmbedding(
                id=str(uuid.uuid4()),
                record_id=record.id,
                chunk_index=index,
                content_text=chunk,
                embedding=vector,
            )
        )

    # 10. Complete job
    now = datetime.now(UTC)
    job.status = (
        JobStatus.NEEDS_REVIEW.value
        if validation_result.needs_review
        else JobStatus.COMPLETED.value
    )
    job.document_type_detected = doc_type
    job.completed_at = now
    if started_at:
        job.processing_time_ms = int((now - started_at).total_seconds() * 1000)

    await db.commit()

    if settings.graph_retrieval_enabled:
        try:
            from app.services.graph_rag.store import index_document

            index_document(str(record.id), stored_text)
        except Exception as exc:
            logger.warning("Graph index failed for record %s: %s", record.id, exc)

    # 10% LLM-judge quality sampling — fire-and-forget, non-blocking.
    # Post-commit side effects: a queue hiccup here must never turn a committed
    # success into a job failure.
    if settings.llm_judge_enabled and hash(job_id) % 10 == 0:
        try:
            await redis.enqueue_job("judge_extraction_sample", job_id=job_id)
            logger.debug("Enqueued LLM judge sampling for job %s", job_id)
        except Exception as exc:
            logger.warning("Judge sampling enqueue failed for job %s: %s", job_id, exc)

    # Publish completion event
    try:
        await publish_event(
            redis,
            job_id,
            {
                "job_id": job_id,
                "status": job.status,
                "progress": JOB_STATUS_PROGRESS[
                    JobStatus.NEEDS_REVIEW
                    if validation_result.needs_review
                    else JobStatus.COMPLETED
                ],
                "message": (
                    f"Extraction complete and queued for review. Document type: {doc_type}"
                    if validation_result.needs_review
                    else f"Extraction complete. Document type: {doc_type}"
                ),
            },
        )
    except Exception as exc:
        logger.warning("Completion event publish failed for job %s: %s", job_id, exc)

    # 11. Schedule webhook delivery as its own ARQ job (never awaited inline;
    # retries re-enqueue deferred so they outlive this job's timeout)
    if job.webhook_url:
        try:
            # The secret crosses the queue as ciphertext; deliver_webhook
            # decrypts only inside the attempt that signs with it.
            await redis.enqueue_job(
                "deliver_webhook",
                job.webhook_url,
                {
                    "event": f"job.{job.status}",
                    "job_id": job_id,
                    "status": job.status,
                    "document_type": doc_type,
                    "record_id": record_id,
                },
                job.webhook_secret_encrypted or "",
                _defer_by=RETRY_DELAYS[0],
                _queue_name=settings.worker_queue,
            )
        except Exception as exc:
            logger.warning("Webhook delivery enqueue failed for job %s: %s", job_id, exc)

    return {"status": job.status, "record_id": record_id, "document_type": doc_type}


async def _finished_result(db: AsyncSession, job: Any) -> dict[str, Any]:
    """What a delivery returns when the job needs no more work."""
    from app.models.record import ExtractedRecord

    existing = await db.execute(select(ExtractedRecord).where(ExtractedRecord.job_id == job.id))
    record = existing.scalars().first()
    return {
        "status": "duplicate_ignored",
        "record_id": str(record.id) if record else "",
        "document_type": job.document_type_detected or "",
    }


# The lines the PDF and email parsers add between the parts of a document.
# An attachment's file name can hold a line break. Its length is capped to keep the search fast.
_PARSER_MARKER = re.compile(
    r"^(?:---PAGE \d+|--- (?:OCR OF PAGE \d+|TABLES|ATTACHMENT: (?s:.{0,500}?)) )---$", re.M
)


def _has_text(text: str) -> bool:
    """Whether the document itself has a letter or digit.

    The parser's markers and the borders of an empty table are not its text.
    """
    return any(c.isalnum() for c in _PARSER_MARKER.sub("", text))


def _without_nul(value: Any) -> Any:
    """*value* with NUL characters removed from every string in it, keys included."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_without_nul(k): _without_nul(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    return value


async def _emit_page_events(
    redis: aioredis.Redis, job_id: str, text: str, total_pages: int
) -> None:
    """Emit EXTRACTING_PAGE SSE events for each page of a multi-page document."""
    # Split text on page markers emitted by pdf_extractor (---PAGE N---)
    from worker.events import publish_event

    page_pattern = re.compile(r"---PAGE \d+---")
    parts = page_pattern.split(text)

    for page_num, _ in enumerate(parts, start=1):
        await publish_event(
            redis,
            job_id,
            {
                "job_id": job_id,
                "status": JobStatus.EXTRACTING_PAGE.value,
                "progress": JOB_STATUS_PROGRESS[JobStatus.EXTRACTING_PAGE],
                "message": f"Extracting page {page_num} of {total_pages}",
                "details": {
                    "stage": "extracting_page",
                    "page": page_num,
                    "total_pages": total_pages,
                },
            },
        )


async def _lock_active_job(db: AsyncSession, job: Any) -> None:
    """Read the job row again and lock it until the next commit. Stop if the job is over."""
    await db.refresh(job, with_for_update=True)
    if job.status in FINISHED_STATUSES:
        raise _JobStoppedError(job)


async def _update_job_status(
    db: AsyncSession, redis: aioredis.Redis, job: Any, status: JobStatus
) -> None:
    """Commit the start of a stage, then publish it."""
    from worker.events import publish_event

    await _lock_active_job(db, job)
    job.status = status.value
    job.progress_pct = JOB_STATUS_PROGRESS.get(status, 0)
    job.stage_detail = status.value

    if status == JobStatus.PREPROCESSING:
        job.started_at = datetime.now(UTC)

    await db.commit()
    await publish_event(
        redis,
        str(job.id),
        {
            "job_id": str(job.id),
            "status": status.value,
            "progress": JOB_STATUS_PROGRESS.get(status, 0),
            "message": f"Status: {status.value}",
        },
    )


async def _fail_job(db: AsyncSession, redis: aioredis.Redis, job_id: str, error: str) -> None:
    from app.models.job import ExtractionJob
    from worker.events import publish_event

    try:
        # Clear a possibly failed transaction, then re-read the committed status.
        await db.rollback()
        job_result = await db.execute(
            select(ExtractionJob).where(ExtractionJob.id == job_id).with_for_update()
        )
        job = job_result.scalar_one_or_none()
        if job:
            if job.status in FINISHED_STATUSES:
                return
            job.status = JobStatus.FAILED.value
            job.error_message = error[:500]
            job.completed_at = datetime.now(UTC)
            await db.commit()
        else:
            return
    except Exception as e:
        logger.error("Failed to update job failure status: %s", e)
        return

    # Publish only after the failed status has been committed successfully.
    await publish_event(
        redis,
        job_id,
        {
            "job_id": job_id,
            "status": JobStatus.FAILED.value,
            "progress": -1,
            "message": f"Failed: {error[:100]}",
        },
    )
