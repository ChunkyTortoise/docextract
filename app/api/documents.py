"""Document upload and management endpoints."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

import arq
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from starlette.concurrency import run_in_threadpool

from app.auth.middleware import require_roles
from app.config import settings
from app.dependencies import get_arq_pool, get_db, get_redis, get_storage
from app.models.api_key import APIKey
from app.models.correction import Correction
from app.models.document import Document
from app.models.feedback import Feedback
from app.models.job import ExtractionJob
from app.models.record import ExtractedRecord
from app.schemas.document_types import DOCUMENT_TYPE_MAP
from app.schemas.responses import UploadResponse
from app.services.job_lock import job_is_running
from app.storage.base import StorageBackend
from app.utils.hashing import hash_file
from app.utils.mime import detect_mime_type, is_allowed_mime_type

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

# PostgreSQL error code for a row lock that NOWAIT could not take.
_LOCK_NOT_AVAILABLE = "55P03"
_BEING_PROCESSED = "Document is being processed. Try again when the job has finished."

# What a caller can put around or between the hex digits of a record id.
_ID_DECORATIONS = ("urn:uuid:", "-", "{", "}", " ", "\t", "\r", "\n")


def _id_digits(column: InstrumentedAttribute[str]) -> ColumnElement[str]:
    """A stored record id reduced to its hex digits, in lower case.

    POST /feedback stores the id as the caller typed it.
    """
    digits = func.lower(column)
    for decoration in _ID_DECORATIONS:
        digits = func.replace(digits, decoration, "")
    return digits


def _safe_filename(filename: str | None) -> str:
    """Basename-only filename; reject traversal / absolute paths."""
    if filename is None or filename == "":
        return "unknown"
    name = Path(filename).name
    if not name or name in {".", ".."}:
        raise HTTPException(400, "Invalid filename")
    return name


def _chosen_document_type(value: str | None) -> str | None:
    """The document type the caller picked, or None when it is left to the classifier."""
    name = "_".join((value or "").lower().split())
    if not name:
        return None
    if name not in DOCUMENT_TYPE_MAP:
        raise HTTPException(
            422, f"document_type_override must be one of: {', '.join(sorted(DOCUMENT_TYPE_MAP))}"
        )
    return name


async def _read_upload_bounded(file: UploadFile) -> bytes:
    """Read upload bytes, enforcing MAX_FILE_SIZE_MB before buffering unbounded."""
    max_bytes = settings.max_file_size_mb * 1024 * 1024
    content_length = file.headers.get("content-length") if file.headers else None
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(400, f"File exceeds {settings.max_file_size_mb}MB limit")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(400, f"File exceeds {settings.max_file_size_mb}MB limit")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/upload", response_model=UploadResponse, status_code=202)
async def upload_document(
    file: UploadFile = File(...),
    document_type_override: str | None = Form(None),
    priority: str = Form("standard"),
    webhook_url: str | None = Form(None),
    webhook_secret: str | None = Form(None),
    force: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    storage: StorageBackend = Depends(get_storage),
    redis: aioredis.Redis = Depends(get_redis),
    arq_pool: arq.ArqRedis = Depends(get_arq_pool),
    api_key: APIKey = Depends(require_roles("operator")),
) -> UploadResponse:
    """Upload a document for processing."""
    chosen_type = _chosen_document_type(document_type_override)
    file_bytes = await _read_upload_bounded(file)

    mime_type = detect_mime_type(file_bytes)
    if not is_allowed_mime_type(mime_type):
        raise HTTPException(415, f"Unsupported file type: {mime_type}")

    if webhook_url:
        from app.api.webhooks import validate_webhook_url

        try:
            await run_in_threadpool(validate_webhook_url, webhook_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    sha256 = hash_file(file_bytes)

    if not force:
        existing = await db.execute(select(Document).where(Document.sha256_hash == sha256))
        doc = existing.scalars().first()
        if doc:
            job_result = await db.execute(
                select(ExtractionJob)
                .where(ExtractionJob.document_id == doc.id)
                .order_by(ExtractionJob.created_at.desc())
            )
            job = job_result.scalars().first()
            return UploadResponse(
                document_id=str(doc.id),
                job_id=str(job.id) if job else "",
                filename=doc.original_filename,
                duplicate=True,
                message="Duplicate document detected. Returning existing job.",
            )

    doc_id = uuid.uuid4()
    safe_name = _safe_filename(file.filename)
    key = f"documents/{doc_id}/{safe_name}"
    await storage.upload(key, file_bytes, mime_type)

    doc = Document(
        id=doc_id,
        original_filename=safe_name,
        stored_path=key,
        mime_type=mime_type,
        file_size_bytes=len(file_bytes),
        sha256_hash=sha256,
        uploaded_by=api_key.id,
    )
    db.add(doc)

    job_id = uuid.uuid4()
    job = ExtractionJob(
        id=job_id,
        document_id=doc_id,
        status="queued",
        priority=priority,
        document_type_override=chosen_type,
        webhook_url=webhook_url,
    )

    if webhook_secret and not settings.aes_key:
        raise HTTPException(
            400,
            "webhook_secret provided but AES_KEY is not configured; refusing to sign with an empty key",
        )
    if webhook_secret:
        from app.services.webhook_sender import encrypt_secret

        job.webhook_secret_encrypted = encrypt_secret(webhook_secret, settings.aes_key)

    db.add(job)
    await db.commit()

    # Commit before enqueue so the queue never sees invisible rows; an enqueue
    # failure leaves committed, recoverable work (the recovery cron re-enqueues
    # queued jobs) instead of a half-recorded upload.
    queued_message = "Document queued for processing."
    try:
        await arq_pool.enqueue_job(
            "process_document",
            str(job_id),
            _queue_name=settings.worker_queue,
            _job_id=str(job_id),
        )
    except Exception as exc:
        logger.warning("Enqueue failed for job %s; deferring to recovery: %s", job_id, exc)
        job.error_message = f"Queue submission deferred to recovery: {exc}"[:500]
        await db.commit()
        queued_message = "Document stored; queue submission deferred to the recovery worker."

    return UploadResponse(
        document_id=str(doc_id),
        job_id=str(job_id),
        filename=safe_name,
        duplicate=False,
        message=queued_message,
    )


@router.post("/batch", status_code=202)
async def batch_upload(
    files: list[UploadFile] = File(...),
    priority: str = Form("standard"),
    force: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    storage: StorageBackend = Depends(get_storage),
    redis: aioredis.Redis = Depends(get_redis),
    arq_pool: arq.ArqRedis = Depends(get_arq_pool),
    api_key: APIKey = Depends(require_roles("operator")),
):
    """Upload multiple documents for processing."""
    job_ids: list[str] = []
    duplicates: list[str] = []
    errors: list[dict] = []

    for uploaded_file in files:
        try:
            filename = _safe_filename(uploaded_file.filename)
        except HTTPException:
            errors.append(
                {"filename": uploaded_file.filename or "unknown", "reason": "invalid_filename"}
            )
            continue
        try:
            file_bytes = await _read_upload_bounded(uploaded_file)
        except HTTPException:
            errors.append({"filename": filename, "reason": "file_too_large"})
            continue

        mime_type = detect_mime_type(file_bytes)
        if not is_allowed_mime_type(mime_type):
            errors.append(
                {"filename": filename, "reason": "unsupported_type", "mime_type": mime_type}
            )
            continue

        sha256 = hash_file(file_bytes)

        # Dedup check
        if not force:
            existing = await db.execute(select(Document).where(Document.sha256_hash == sha256))
            doc = existing.scalars().first()
            if doc:
                duplicates.append(uploaded_file.filename or "unknown")
                continue

        doc_id = uuid.uuid4()
        key = f"documents/{doc_id}/{filename}"
        await storage.upload(key, file_bytes, mime_type)

        doc = Document(
            id=doc_id,
            original_filename=filename,
            stored_path=key,
            mime_type=mime_type,
            file_size_bytes=len(file_bytes),
            sha256_hash=sha256,
            uploaded_by=api_key.id,
        )
        db.add(doc)

        job_id = uuid.uuid4()
        job = ExtractionJob(
            id=job_id,
            document_id=doc_id,
            status="queued",
            priority=priority,
        )
        db.add(job)
        await db.flush()

        job_ids.append(str(job_id))

    await db.commit()

    # Enqueue only after the commit: workers can never observe invisible rows,
    # and a mid-batch failure can never leave queued-but-deleted work behind.
    deferred: list[str] = []
    for job_id in job_ids:
        try:
            await arq_pool.enqueue_job(
                "process_document",
                job_id,
                _queue_name=settings.worker_queue,
                _job_id=job_id,
            )
        except Exception as exc:
            # Committed and recoverable: the recovery cron re-enqueues it.
            logger.warning("Enqueue failed for batch job %s; deferring: %s", job_id, exc)
            deferred.append(job_id)
            errors.append({"job_id": job_id, "reason": "enqueue_deferred_to_recovery"})

    return {"job_ids": job_ids, "duplicates": duplicates, "errors": errors, "deferred": deferred}


async def _delete_document_rows(db: AsyncSession, document_id: str) -> list[str]:
    """Delete the rows that belong to a document and return its record ids. The caller commits.

    Deleting jobs and records cascades to content_embeddings and validation_errors.
    corrections and feedback name their record without a foreign key, so they are
    deleted here. eval_log rows lose their job link, and audit_logs are kept.
    """
    # The worker locks its job row only while it writes a stage. NOWAIT, so that a delete
    # that meets such a write answers 409 like one that meets a running model call.
    try:
        jobs = await db.execute(
            select(ExtractionJob.id)
            .where(ExtractionJob.document_id == document_id)
            .with_for_update(nowait=True)
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _LOCK_NOT_AVAILABLE:
            raise
        raise HTTPException(409, _BEING_PROCESSED) from exc
    job_ids = jobs.scalars().all()
    # The job lock is what shows that a worker is running. An in-progress status does not:
    # a worker that died leaves one behind.
    for job_id in job_ids:
        if await job_is_running(db, job_id):
            raise HTTPException(409, _BEING_PROCESSED)

    # Locked so that a review in progress finishes before its correction is deleted.
    records = await db.execute(
        select(ExtractedRecord.id)
        .where(
            or_(
                ExtractedRecord.document_id == document_id,
                ExtractedRecord.job_id.in_(job_ids),
            )
        )
        .with_for_update()
    )
    record_ids = records.scalars().all()

    digits = [uuid.UUID(str(record_id)).hex for record_id in record_ids]
    await db.execute(delete(Correction).where(_id_digits(Correction.record_id).in_(digits)))
    await db.execute(delete(Feedback).where(_id_digits(Feedback.record_id).in_(digits)))
    await db.execute(delete(ExtractedRecord).where(ExtractedRecord.id.in_(record_ids)))
    await db.execute(delete(ExtractionJob).where(ExtractionJob.id.in_(job_ids)))
    await db.execute(delete(Document).where(Document.id == document_id))
    return [str(record_id) for record_id in record_ids]


async def _delete_graph_entries(db: AsyncSession, document_id: str, record_ids: list[str]) -> None:
    """Take the records out of the graph store, or roll the delete back and answer 503.

    Runs whatever graph_retrieval_enabled says: a file from when it was on still holds text.
    """
    from app.services.graph_rag.store import remove_documents

    try:
        await run_in_threadpool(remove_documents, record_ids)
    except Exception as exc:
        logger.error("Graph cleanup failed, document %s not deleted: %r", document_id, exc)
        await db.rollback()
        raise HTTPException(
            503, "Could not remove the document from the search graph. Nothing was deleted."
        ) from exc


async def _delete_unshared_file(db: AsyncSession, storage: StorageBackend, key: str) -> None:
    """Delete a stored file that no document points to. Failures are only logged."""
    try:
        others = await db.execute(select(Document.id).where(Document.stored_path == key).limit(1))
        if others.first() is None:
            await storage.delete(key)
    except Exception as exc:
        # The rows are already gone, so the request still succeeded.
        logger.error("Left a file behind after deleting its document: %s (%r)", key, exc)


@router.delete("/{document_id}")
async def delete_document(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    storage: StorageBackend = Depends(get_storage),
    api_key: APIKey = Depends(require_roles("operator")),
) -> Response:
    """Delete a document, its jobs and records, then its stored file.

    The file is kept if another document uses it. Returns 409 while a worker is
    processing the document, and 503 if the graph store cannot be cleaned.
    SECURITY.md lists what a delete leaves behind.
    """
    try:
        # Canonical text, the form ids are compared in elsewhere in the API.
        doc_id = str(uuid.UUID(document_id))
    except ValueError:
        raise HTTPException(404, "Document not found") from None

    # Locked so that a second delete of the same document waits and then gets 404.
    # FOR NO KEY UPDATE, because the worker holds FOR KEY SHARE on this row while it
    # stores the record. FOR UPDATE would wait for that instead of answering 409.
    result = await db.execute(
        select(Document).where(Document.id == doc_id).with_for_update(key_share=True)
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    stored_path = doc.stored_path

    record_ids = await _delete_document_rows(db, doc_id)
    # Before the commit, so that a failure leaves the document there to delete again
    await _delete_graph_entries(db, doc_id, record_ids)
    await db.commit()

    await _delete_unshared_file(db, storage, stored_path)
    return Response(status_code=204)
