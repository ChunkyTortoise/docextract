"""Tests for worker tasks — pipeline orchestrator."""
from __future__ import annotations

import asyncio
import sys
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from arq import Retry

from app.config import settings
from app.services.claude_extractor import extract as real_extract
from app.services.validator import validate as real_validate
from app.services.webhook_sender import RETRY_DELAYS

# Six stages, each committed so that others can see it, then the record with the final status.
COMMITS_PER_RUN = 7

# ---- Stub out heavy optional dependencies before importing worker.tasks ----

def _ensure_stub(module_name: str) -> None:
    """Insert a stub module if the real one isn't available."""
    if module_name not in sys.modules:
        sys.modules[module_name] = MagicMock()


# Stub modules that may not be installed in test environment
for _mod in [
    "fitz",
    "pdfplumber",
    "pytesseract",
    "paddleocr",
    "cv2",
    "sentence_transformers",
    "magic",
    "anthropic",
    "instructor",
    "pgvector",
    "pgvector.sqlalchemy",
]:
    _ensure_stub(_mod)


@pytest.fixture
def job_id():
    return str(uuid.uuid4())


@pytest.fixture
def mock_job(job_id):
    """Create a mock ExtractionJob."""
    job = MagicMock()
    job.id = job_id
    job.document_id = uuid.uuid4()
    job.status = "queued"
    job.started_at = None
    job.completed_at = None
    job.webhook_url = None
    job.webhook_secret_encrypted = None
    job.progress_pct = 0
    job.stage_detail = None
    job.document_type_detected = None
    job.document_type_override = None
    job.error_message = None
    return job


@pytest.fixture
def mock_document():
    """Create a mock Document."""
    doc = MagicMock()
    doc.id = uuid.uuid4()
    doc.original_filename = "invoice.pdf"
    doc.stored_path = "uploads/invoice.pdf"
    doc.mime_type = "application/pdf"
    return doc


@pytest.fixture
def mock_redis():
    return AsyncMock()


class TestProcessDocumentTopLevel:
    """Tests using patched _process to verify error handling."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("job_try", [1, 2])
    async def test_transient_error_requests_retry(self, job_id, mock_redis, job_try):
        """Early transient failures schedule retry without terminal failure."""
        from worker.tasks import process_document

        with patch("worker.tasks.AsyncSessionLocal") as mock_session_cls:
            mock_db = AsyncMock()
            mock_session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            mock_session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            with patch("worker.tasks._process", side_effect=ConnectionError("redis down")):
                with patch("worker.tasks._fail_job", new_callable=AsyncMock) as fail:
                    with pytest.raises(Retry) as exc:
                        await process_document({"redis": mock_redis, "job_try": job_try}, job_id)
                    assert 0 < exc.value.defer_score <= 2000
                    fail.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("job_try", "outcome"), [(1, Retry), (3, ConnectionError)])
    async def test_job_does_not_run_without_its_lock(self, job_id, mock_redis, job_try, outcome):
        """Another worker may hold the lock, so its job is neither run nor marked failed here."""
        from worker.tasks import process_document

        db = AsyncMock()
        db.bind = MagicMock()
        db.bind.dialect.name = "postgresql"
        db.bind.connect = AsyncMock(side_effect=ConnectionError("no more connections"))
        with patch("worker.tasks.AsyncSessionLocal") as session:
            session.return_value.__aenter__ = AsyncMock(return_value=db)
            session.return_value.__aexit__ = AsyncMock(return_value=False)
            with (
                patch("worker.tasks._process", new_callable=AsyncMock) as process,
                patch("worker.tasks._fail_job", new_callable=AsyncMock) as fail,
                pytest.raises(outcome),
            ):
                await process_document({"redis": mock_redis, "job_try": job_try}, job_id)
        process.assert_not_awaited()
        fail.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_permanent_error_returns_failed(self, job_id, mock_redis):
        """Test that permanent errors return failed status."""
        from worker.tasks import process_document

        with patch("worker.tasks.AsyncSessionLocal") as mock_session_cls:
            mock_db = AsyncMock()
            mock_session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            mock_session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            with patch("worker.tasks._process", side_effect=ValueError("bad document")):
                with patch("worker.tasks._fail_job", new_callable=AsyncMock):
                    result = await process_document({"redis": mock_redis}, job_id)

        assert result["status"] == "failed"
        assert "bad document" in result["error"]

    @pytest.mark.asyncio
    async def test_httpx_timeout_is_transient(self, job_id, mock_redis):
        """Test that httpx.TimeoutException triggers retry."""
        from worker.tasks import process_document

        with patch("worker.tasks.AsyncSessionLocal") as mock_session_cls:
            mock_db = AsyncMock()
            mock_session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
            mock_session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            with patch("worker.tasks._process", side_effect=httpx.ReadTimeout("timeout")):
                with patch("worker.tasks._fail_job", new_callable=AsyncMock) as fail:
                    with pytest.raises(Retry):
                        await process_document({"redis": mock_redis, "job_try": 1}, job_id)
                    fail.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_final_transient_attempt_marks_failed_and_reraises(self, job_id, mock_redis):
        from worker.tasks import process_document

        db = AsyncMock()
        with patch("worker.tasks.AsyncSessionLocal") as session:
            session.return_value.__aenter__ = AsyncMock(return_value=db)
            session.return_value.__aexit__ = AsyncMock(return_value=False)
            with patch("worker.tasks._process", side_effect=ConnectionError("unavailable")):
                with patch("worker.tasks._fail_job", new_callable=AsyncMock) as fail:
                    with pytest.raises(ConnectionError, match="unavailable"):
                        await process_document({"redis": mock_redis, "job_try": 3}, job_id)
                    fail.assert_awaited_once_with(db, mock_redis, job_id, "unavailable")

    @pytest.mark.asyncio
    async def test_final_transient_error_survives_failed_event_publication(self, job_id, mock_redis):
        """Failure reporting must not replace the exhausted pipeline error."""
        from redis.exceptions import ConnectionError as RedisConnectionError

        from worker.tasks import process_document

        original = httpx.ReadTimeout("provider timed out")
        job = SimpleNamespace(status="extracting_data")
        db = AsyncMock()
        db.execute.return_value.scalar_one_or_none = MagicMock(return_value=job)
        with patch("worker.tasks.AsyncSessionLocal") as session:
            session.return_value.__aenter__ = AsyncMock(return_value=db)
            session.return_value.__aexit__ = AsyncMock(return_value=False)
            with patch("worker.tasks._process", side_effect=original):
                with patch("worker.events.publish_event", side_effect=RedisConnectionError("Redis down")):
                    with pytest.raises(httpx.ReadTimeout) as exc:
                        await process_document({"redis": mock_redis, "job_try": 3}, job_id)
        assert exc.value is original
        assert job.status == "failed"
        assert job.error_message == "provider timed out"
        db.commit.assert_awaited_once()


class TestProcessPipeline:
    """Tests for _process pipeline with fully mocked dependencies."""

    @pytest.fixture
    def pipeline_mocks(self, mock_job, mock_document):
        """Set up all mocks for _process."""
        from app.services.classifier import ClassificationResult
        from app.services.claude_extractor import ExtractionResult
        from app.services.pdf_extractor import ExtractedContent
        from app.services.validator import ValidationResult

        mock_db = AsyncMock()
        job_result = MagicMock()
        job_result.scalar_one_or_none.return_value = mock_job
        doc_result = MagicMock()
        doc_result.scalar_one.return_value = mock_document
        mock_db.execute = AsyncMock(side_effect=[job_result, doc_result])
        mock_db.flush = AsyncMock()
        mock_db.commit = AsyncMock()
        mock_db.add = MagicMock()

        mock_storage = AsyncMock()
        mock_storage.download = AsyncMock(return_value=b"%PDF-1.4 test")

        patches = [
            patch("app.dependencies.get_storage", AsyncMock(return_value=mock_storage)),
            patch("app.utils.mime.detect_mime_type", return_value="application/pdf"),
            patch(
                "worker.tasks.run_parse_subprocess",
                return_value=ExtractedContent(
                    text="Invoice #12345\nTotal: $500.00", metadata={}, page_count=1
                ),
            ),
            patch(
                "app.services.classifier.classify",
                new_callable=AsyncMock,
                return_value=ClassificationResult(
                    doc_type="invoice", confidence=0.95, reasoning="Invoice detected"
                ),
            ),
            patch(
                "app.services.claude_extractor.extract",
                new_callable=AsyncMock,
                return_value=ExtractionResult(
                    data={"invoice_number": "12345", "total_amount": 500.00},
                    confidence=0.92,
                ),
            ),
            patch(
                "app.services.validator.validate",
                return_value=ValidationResult(
                    is_valid=True, errors=[], needs_review=False, confidence=0.92
                ),
            ),
            patch(
                "app.services.embedder.embed_batch",
                new=AsyncMock(side_effect=lambda texts, db=None, deadline=None: [[0.1] * 768 for _ in texts]),
            ),
            patch("worker.events.publish_event", new_callable=AsyncMock),
        ]

        started = [p.start() for p in patches]

        return mock_db, patches, started

    @pytest.mark.asyncio
    async def test_pipeline_completes_successfully(
        self, job_id, mock_redis, pipeline_mocks
    ):
        mock_db, patches, _ = pipeline_mocks
        try:
            from worker.tasks import _process
            result = await _process(mock_db, mock_redis, job_id)

            assert result["status"] == "completed"
            assert "record_id" in result
            assert result["document_type"] == "invoice"
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text",
        [
            "Total 5",
            "\n\n---PAGE 2---\n\nTotal 5",
            "\n--- ATTACHMENT: a.pdf ---\nTotal 5\n--- ATTACHMENT: b.pdf ---\n",
        ],
    )
    async def test_chosen_document_type_is_used_instead_of_classifying(
        self, job_id, mock_job, mock_redis, pipeline_mocks, text
    ):
        """The type picked at upload decides the schema, and no classifier call is paid for."""
        from app.schemas.document_types import ReceiptSchema

        mock_db, patches, started = pipeline_mocks
        parse, classify, extract = started[2], started[3], started[4]
        parse.return_value.text = text
        mock_job.document_type_override = "receipt"
        try:
            from worker.tasks import _process
            result = await _process(mock_db, mock_redis, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["document_type"] == "receipt"
        assert mock_job.document_type_detected == "receipt"
        assert extract.await_args.args[1:3] == ("receipt", ReceiptSchema)
        classify.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text",
        [
            "",
            " \n ",
            "\n\n---PAGE 2---\n\n\n\n---PAGE 3---\n\n",
            "\n\n--- ATTACHMENT: scan --- 1.pdf ---\n\n\n---PAGE 2---\n\n",
            "\n\n--- TABLES ---\n\n|  |  |\n| --- | --- |\n|  |  |",
            "\n\n--- ATTACHMENT: a\nb.pdf ---\n\n\n---PAGE 2---\n\n",
        ],
    )
    async def test_document_with_no_text_goes_to_review_even_with_a_chosen_type(
        self, job_id, mock_job, mock_redis, pipeline_mocks, text
    ):
        """There is nothing to extract from a blank page, so the choice must not finish the job."""
        from app.services.classifier import ClassificationResult

        mock_db, patches, started = pipeline_mocks
        parse, classify, extract = started[2], started[3], started[4]
        parse.return_value.text = text
        classify.return_value = ClassificationResult(
            doc_type="unknown", confidence=0.0, reasoning="Blank"
        )
        extract.side_effect = real_extract
        mock_job.document_type_override = "invoice"
        try:
            from worker.tasks import _process
            result = await _process(mock_db, mock_redis, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["status"] == "needs_review"
        assert result["document_type"] == "unknown"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored", [None, "", "unknown", "Receipt", "tax_form"])
    async def test_document_is_classified_when_no_usable_type_was_stored(
        self, job_id, mock_job, mock_redis, pipeline_mocks, stored
    ):
        """Jobs saved before uploads were checked can hold any text."""
        mock_db, patches, started = pipeline_mocks
        classify = started[3]
        mock_job.document_type_override = stored
        try:
            from worker.tasks import _process
            result = await _process(mock_db, mock_redis, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["document_type"] == "invoice"
        classify.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_worker_entrypoint_completes_valid_extraction(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        """The ARQ entry point commits and reports a valid extraction as completed."""
        mock_db, patches, _ = pipeline_mocks
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=mock_db)
        session.__aexit__ = AsyncMock(return_value=False)

        try:
            with (
                patch("worker.tasks.AsyncSessionLocal", return_value=session),
                patch("worker.tasks._start_task_span", return_value=None),
            ):
                from worker.tasks import process_document

                result = await process_document({"redis": mock_redis}, job_id)

            assert result["status"] == "completed"
            assert mock_job.status == "completed"
            assert mock_db.commit.await_count == COMMITS_PER_RUN
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("judge_enabled", "id_hash", "expected_calls"),
        [(True, 20, 1), (False, 20, 0), (True, 21, 0)],
    )
    async def test_judge_sampling_is_queued_only_for_sampled_ids_when_enabled(
        self, mock_redis, pipeline_mocks, monkeypatch, judge_enabled, id_hash, expected_calls
    ):
        class JobId(str):
            def __hash__(self):
                return id_hash

        monkeypatch.setattr(settings, "llm_judge_enabled", judge_enabled)
        mock_db, patches, _ = pipeline_mocks
        job_id = JobId(uuid.uuid4())
        try:
            from worker.tasks import _process

            await _process(mock_db, mock_redis, job_id)
        finally:
            for p in patches:
                p.stop()

        judge_calls = [
            c for c in mock_redis.enqueue_job.await_args_list
            if c.args[0] == "judge_extraction_sample"
        ]
        assert len(judge_calls) == expected_calls
        assert all(c.kwargs == {"job_id": job_id} for c in judge_calls)

    @pytest.mark.asyncio
    async def test_vision_ingestion_in_worker_context_does_not_raise(
        self, job_id, mock_redis, pipeline_mocks, monkeypatch
    ):
        """Real async ingest runs the vision branch inside the worker event loop.

        Regression lock for H1: ``ingest`` used to call ``asyncio.run`` inside
        the worker's running loop, raising RuntimeError when vision was
        enabled. The real (unmocked) ``ingest`` must complete the vision path;
        only the vision API client is mocked.
        """
        from app.services.vision_extractor import ExtractedContent as VisionContent

        monkeypatch.setattr(
            "app.services.ingestion.settings.ocr_engine", "vision", raising=False
        )

        mock_db, patches, _ = pipeline_mocks
        # Stop the parse-subprocess mock and run the real async ingest
        # in-process (mocks do not cross the spawn boundary). It still runs
        # on a worker thread, as the subprocess child would.
        patches[2].stop()
        patches.remove(patches[2])
        from app.services.ingestion import ingest as real_ingest

        def _in_process_parse(file_bytes, mime_type, filename, deadline=None):
            return asyncio.run(
                real_ingest(file_bytes, mime_type, filename, deadline=deadline)
            )

        in_process = patch(
            "worker.tasks.run_parse_subprocess", side_effect=_in_process_parse
        )
        in_process.start()
        patches.append(in_process)
        # Point MIME detection at an image MIME handled by the vision branch.
        patches[1].stop()
        patches.remove(patches[1])
        image_mime = patch(
            "app.utils.mime.detect_mime_type", return_value="image/png"
        )
        image_mime.start()
        patches.append(image_mime)
        # Mock only the vision API call; ingestion's vision branch stays real.
        vision_mock = patch(
            "app.services.vision_extractor.extract_vision",
            new_callable=AsyncMock,
            return_value=VisionContent(
                text="Invoice #12345\nTotal: $500.00",
                metadata={"extraction_method": "vision", "_injection_defended": True},
                page_count=1,
            ),
        )
        vision_mock.start()
        patches.append(vision_mock)

        try:
            from worker.tasks import _process

            result = await _process(mock_db, mock_redis, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["status"] == "completed"
        assert result["document_type"] == "invoice"

    @pytest.mark.parametrize(
        ("extractor_errors", "expected_message"),
        [
            (
                ["Instructor retry exhausted after 3 attempts: invalid output"],
                "Instructor retry exhausted after 3 attempts: invalid output",
            ),
            ([], "Extraction output failed schema validation"),
        ],
    )
    @pytest.mark.asyncio
    async def test_worker_entrypoint_routes_schema_invalid_output_to_review(
        self,
        job_id,
        mock_job,
        mock_redis,
        pipeline_mocks,
        extractor_errors,
        expected_message,
    ):
        """A schema-invalid extractor result remains visible at the worker boundary."""
        from app.models.record import ExtractedRecord
        from app.models.validation_error import ValidationError as ValidationErrorModel
        from app.services.claude_extractor import ExtractionResult

        mock_db, patches, started = pipeline_mocks
        publish_event = started[-1]
        mock_job.webhook_url = "https://example.com/hook"
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=mock_db)
        session.__aexit__ = AsyncMock(return_value=False)

        try:
            with (
                patch("worker.tasks.AsyncSessionLocal", return_value=session),
                patch("worker.tasks._start_task_span", return_value=None),
                patch(
                    "app.services.claude_extractor.extract",
                    new_callable=AsyncMock,
                    return_value=ExtractionResult(
                        data={},
                        confidence=0.0,
                        schema_valid=False,
                        validation_errors=extractor_errors,
                    ),
                ),
            ):
                from worker.tasks import process_document

                result = await process_document({"redis": mock_redis}, job_id)

            records = [
                call.args[0]
                for call in mock_db.add.call_args_list
                if isinstance(call.args[0], ExtractedRecord)
            ]
            extraction_errors = [
                call.args[0]
                for call in mock_db.add.call_args_list
                if isinstance(call.args[0], ValidationErrorModel)
                and call.args[0].rule_name == "SCHEMA_VALIDATION_FAILED"
            ]

            assert result["status"] == "needs_review"
            assert mock_job.status == "needs_review"
            assert len(records) == 1
            assert records[0].validation_status == "pending_review"
            assert records[0].needs_review is True
            assert len(extraction_errors) == 1
            assert extraction_errors[0].message == expected_message
            assert mock_db.commit.await_count == COMMITS_PER_RUN
            assert publish_event.await_args_list[-1].args[2]["status"] == "needs_review"
            webhook_calls = [
                c for c in mock_redis.enqueue_job.await_args_list
                if c.args and c.args[0] == "deliver_webhook"
            ]
            assert len(webhook_calls) == 1
            webhook_payload = webhook_calls[0].args[2]
            assert webhook_payload["event"] == "job.needs_review"
            assert webhook_payload["status"] == "needs_review"
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_correction_that_does_not_fit_keeps_the_first_value_for_review(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        """The stored record keeps the valid number, and a person is told about the bad one."""
        import json

        from app.models.record import ExtractedRecord

        mock_db, patches, _ = pipeline_mocks
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=mock_db)
        session.__aexit__ = AsyncMock(return_value=False)

        first = {"invoice_number": "INV-001", "total_amount": 100.0, "_confidence": 0.1}
        text = MagicMock(type="text", text=json.dumps(first))
        tool = MagicMock(type="tool_use", input={"corrections": {"total_amount": "a hundred"}})
        tool.name = "apply_corrections"
        client = MagicMock()
        client.messages.create = AsyncMock(
            side_effect=[MagicMock(content=[text]), MagicMock(content=[tool])]
        )

        try:
            with (
                patch("worker.tasks.AsyncSessionLocal", return_value=session),
                patch("worker.tasks._start_task_span", return_value=None),
                patch("app.services.claude_extractor.extract", new=real_extract),
                patch("app.services.claude_extractor.AsyncAnthropic", return_value=client),
                patch("instructor.from_anthropic", new=lambda c, **kw: c),
            ):
                from worker.tasks import process_document

                await process_document({"redis": mock_redis}, job_id)

            assert client.messages.create.await_count == 2
            added = [call.args[0] for call in mock_db.add.call_args_list]
            records = [r for r in added if isinstance(r, ExtractedRecord)]
            assert [r.validation_status for r in records] == ["pending_review"]
            assert records[0].extracted_data["total_amount"] == 100.0
            assert "total_amount" in records[0].review_reason
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_job_not_found_raises(self, mock_redis, pipeline_mocks):
        mock_db, patches, _ = pipeline_mocks
        try:
            # Override db to return None for job
            no_job_result = MagicMock()
            no_job_result.scalar_one_or_none.return_value = None
            mock_db.execute = AsyncMock(return_value=no_job_result)

            from worker.tasks import _process
            with pytest.raises(ValueError, match="not found"):
                await _process(mock_db, mock_redis, "nonexistent-id")
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_process_document_schedules_delivery_without_awaiting_it(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        """process_document enqueues a deferred deliver_webhook job and returns
        without performing any delivery HTTP itself (lane A P0 acceptance)."""
        mock_db, patches, _ = pipeline_mocks
        mock_job.webhook_url = "https://example.com/hook"
        mock_job.webhook_secret_encrypted = None

        try:
            with (
                patch("worker.tasks.AsyncSessionLocal") as session_cls,
                patch("app.services.webhook_sender.httpx.AsyncClient") as http_client,
            ):
                session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
                session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

                from worker.tasks import process_document

                result = await process_document({"redis": mock_redis}, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["status"] == "completed"

        delivery_calls = [
            c
            for c in mock_redis.enqueue_job.call_args_list
            if c.args and c.args[0] == "deliver_webhook"
        ]
        assert len(delivery_calls) == 1
        call = delivery_calls[0]
        assert call.args[1] == "https://example.com/hook"
        assert call.args[2]["event"] == "job.completed"
        assert call.args[2]["record_id"] == result["record_id"]
        assert call.args[3] == ""  # no encrypted secret configured
        assert call.kwargs["_defer_by"] == RETRY_DELAYS[0]
        assert call.kwargs["_queue_name"] == settings.worker_queue

        # Delivery was scheduled, never awaited inline: no HTTP happened here.
        http_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_delivery_enqueue_passes_secret_ciphertext_untouched(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        """The secret reaches the queue as ciphertext; enqueue never decrypts."""
        mock_db, patches, _ = pipeline_mocks
        mock_job.webhook_url = "https://example.com/hook"
        mock_job.webhook_secret_encrypted = "b64-ciphertext"

        try:
            with (
                patch("worker.tasks.AsyncSessionLocal") as session_cls,
                patch("app.services.webhook_sender.httpx.AsyncClient") as http_client,
            ):
                session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
                session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

                from worker.tasks import process_document

                result = await process_document({"redis": mock_redis}, job_id)
        finally:
            for p in patches:
                p.stop()

        assert result["status"] == "completed"

        delivery_calls = [
            c
            for c in mock_redis.enqueue_job.call_args_list
            if c.args and c.args[0] == "deliver_webhook"
        ]
        assert len(delivery_calls) == 1
        assert delivery_calls[0].args[3] == "b64-ciphertext"
        http_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_validation_errors_stored(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        from app.services.validator import ErrorSeverity, ValidationError, ValidationResult

        mock_db, patches, started = pipeline_mocks

        # Override validate to return errors
        validate_patch = patch(
            "app.services.validator.validate",
            return_value=ValidationResult(
                is_valid=False,
                errors=[
                    ValidationError(
                        field_path="total_amount",
                        error_type="CALCULATION_MISMATCH",
                        message="Total doesn't match",
                        severity=ErrorSeverity.ERROR,
                    ),
                ],
                needs_review=True,
                confidence=0.5,
            ),
        )

        try:
            validate_patch.start()
            from worker.tasks import _process
            result = await _process(mock_db, mock_redis, job_id)

            assert result["status"] == "needs_review"
            # db.add called for: record + audit_log + validation_error + embedding = 4
            assert mock_db.add.call_count == 4
        finally:
            validate_patch.stop()
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_failed_business_rule_is_queued_for_review_with_its_message(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        from app.models.record import ExtractedRecord
        from app.services.claude_extractor import ExtractionResult

        mock_db, patches, _ = pipeline_mocks
        extraction = ExtractionResult(
            data={"invoice_number": "12345", "subtotal": 100.0, "total_amount": 500.0},
            confidence=0.92,
        )

        try:
            with (
                patch("app.services.validator.validate", new=real_validate),
                patch(
                    "app.services.claude_extractor.extract",
                    new=AsyncMock(return_value=extraction),
                ),
            ):
                from worker.tasks import _process

                result = await _process(mock_db, mock_redis, job_id)

            assert result["status"] == "needs_review"
            assert mock_job.status == "needs_review"
            added = [call.args[0] for call in mock_db.add.call_args_list]
            (record,) = (r for r in added if isinstance(r, ExtractedRecord))
            assert record.validation_status == "pending_review"
            assert "Total 500.0 != subtotal 100.0" in record.review_reason
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_a_value_the_text_does_not_print_goes_to_review(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        """The text prints the number and a total of 500.00, and no due date."""
        from app.models.record import ExtractedRecord
        from app.models.validation_error import ValidationError as StoredError
        from app.services.claude_extractor import ExtractionResult

        mock_db, patches, _ = pipeline_mocks
        extraction = ExtractionResult(
            data={"invoice_number": "12345", "total_amount": 500.0, "due_date": "2031-07-09"},
            confidence=0.99,
        )

        try:
            with (
                patch("app.services.validator.validate", new=real_validate),
                patch(
                    "app.services.claude_extractor.extract",
                    new=AsyncMock(return_value=extraction),
                ),
            ):
                from worker.tasks import _process

                result = await _process(mock_db, mock_redis, job_id)

            assert result["status"] == "needs_review"
            added = [call.args[0] for call in mock_db.add.call_args_list]
            (record,) = (r for r in added if isinstance(r, ExtractedRecord))
            assert record.validation_status == "pending_review"
            assert "due_date is not printed in the text that was read" in record.review_reason
            assert "2031" not in record.review_reason
            (error,) = (r for r in added if isinstance(r, StoredError))
            assert (error.field_name, error.rule_name) == ("due_date", "NOT_IN_TEXT")
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_invoice_number_from_another_box_is_queued_for_review(
        self, job_id, mock_job, mock_redis, pipeline_mocks
    ):
        from app.models.record import ExtractedRecord
        from app.services.pdf_extractor import ExtractedContent

        mock_db, patches, _ = pipeline_mocks
        parsed = ExtractedContent(text="Purchase Order # 12345\nTotal: $500.00", page_count=1)
        try:
            with (
                patch("app.services.validator.validate", new=real_validate),
                patch("worker.tasks.run_parse_subprocess", return_value=parsed),
            ):
                from worker.tasks import _process

                result = await _process(mock_db, mock_redis, job_id)

            assert result["status"] == "needs_review"
            added = [call.args[0] for call in mock_db.add.call_args_list]
            (record,) = (r for r in added if isinstance(r, ExtractedRecord))
            assert "not printed next to an invoice-number label" in record.review_reason
        finally:
            for p in patches:
                p.stop()

    def _pii_overrides(self):
        from app.services.claude_extractor import ExtractionResult
        from app.services.pdf_extractor import ExtractedContent

        extract_patch = patch(
            "app.services.claude_extractor.extract",
            new_callable=AsyncMock,
            return_value=ExtractionResult(
                data={"customer_ssn": "123-45-6789", "total_amount": 500.00},
                confidence=0.92,
            ),
        )
        ingest_patch = patch(
            "worker.tasks.run_parse_subprocess",
            return_value=ExtractedContent(
                text="Customer SSN 123-45-6789\nTotal: $500.00",
                metadata={},
                page_count=1,
            ),
        )
        return extract_patch, ingest_patch

    @staticmethod
    def _added_record(mock_db):
        from app.models.record import ExtractedRecord

        records = [
            c.args[0]
            for c in mock_db.add.call_args_list
            if isinstance(c.args[0], ExtractedRecord)
        ]
        assert len(records) == 1
        return records[0]

    @pytest.mark.asyncio
    async def test_pii_redacted_before_persistence_when_enabled(
        self, job_id, mock_redis, pipeline_mocks, monkeypatch
    ):
        import json

        from app.config import settings

        mock_db, patches, _ = pipeline_mocks
        monkeypatch.setattr(settings, "pii_redaction_enabled", True)
        extract_patch, ingest_patch = self._pii_overrides()
        try:
            extract_patch.start()
            ingest_patch.start()
            from worker.tasks import _process

            await _process(mock_db, mock_redis, job_id)
            record = self._added_record(mock_db)
            stored = json.dumps(record.extracted_data)
            assert "123-45-6789" not in stored
            assert "[SSN]" in stored
            assert "123-45-6789" not in (record.raw_text or "")
        finally:
            ingest_patch.stop()
            extract_patch.stop()
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_pii_stored_raw_when_flag_disabled(
        self, job_id, mock_redis, pipeline_mocks, monkeypatch
    ):
        import json

        from app.config import settings

        mock_db, patches, _ = pipeline_mocks
        monkeypatch.setattr(settings, "pii_redaction_enabled", False)
        extract_patch, ingest_patch = self._pii_overrides()
        try:
            extract_patch.start()
            ingest_patch.start()
            from worker.tasks import _process

            await _process(mock_db, mock_redis, job_id)
            record = self._added_record(mock_db)
            assert "123-45-6789" in json.dumps(record.extracted_data)
        finally:
            ingest_patch.stop()
            extract_patch.stop()
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_pii_redacted_from_embedding_and_graph_text_when_enabled(
        self, job_id, mock_redis, pipeline_mocks, monkeypatch
    ):
        from app.config import settings
        from app.models.embedding import DocumentEmbedding

        mock_db, patches, _ = pipeline_mocks
        monkeypatch.setattr(settings, "pii_redaction_enabled", True)
        monkeypatch.setattr(settings, "graph_retrieval_enabled", True)
        extract_patch, ingest_patch = self._pii_overrides()
        graph_patch = patch("app.services.graph_rag.store.index_document")
        try:
            extract_patch.start()
            ingest_patch.start()
            index_document = graph_patch.start()
            from worker.tasks import _process

            await _process(mock_db, mock_redis, job_id)

            embeddings = [
                c.args[0]
                for c in mock_db.add.call_args_list
                if isinstance(c.args[0], DocumentEmbedding)
            ]
            assert len(embeddings) == 1
            assert "123-45-6789" not in embeddings[0].content_text
            assert "[SSN]" in embeddings[0].content_text
            index_document.assert_called_once()
            graph_text = index_document.call_args.args[1]
            assert "123-45-6789" not in graph_text
            assert "[SSN]" in graph_text
        finally:
            graph_patch.stop()
            ingest_patch.stop()
            extract_patch.stop()
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_embedding_text_stored_raw_when_flag_disabled(
        self, job_id, mock_redis, pipeline_mocks, monkeypatch
    ):
        from app.config import settings
        from app.models.embedding import DocumentEmbedding

        mock_db, patches, _ = pipeline_mocks
        monkeypatch.setattr(settings, "pii_redaction_enabled", False)
        extract_patch, ingest_patch = self._pii_overrides()
        try:
            extract_patch.start()
            ingest_patch.start()
            from worker.tasks import _process

            await _process(mock_db, mock_redis, job_id)

            embeddings = [
                c.args[0]
                for c in mock_db.add.call_args_list
                if isinstance(c.args[0], DocumentEmbedding)
            ]
            assert len(embeddings) == 1
            assert "123-45-6789" in embeddings[0].content_text
        finally:
            ingest_patch.stop()
            extract_patch.stop()
            for p in patches:
                p.stop()


class TestFailJob:
    @pytest.mark.asyncio
    async def test_fail_job_updates_status(self, job_id, mock_redis):
        """Test _fail_job sets status to FAILED and publishes event."""
        mock_job = MagicMock()
        mock_job.status = "processing"

        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_job
        mock_db.execute = AsyncMock(return_value=mock_result)

        with patch("worker.events.publish_event", new_callable=AsyncMock) as mock_publish:
            from worker.tasks import _fail_job
            await _fail_job(mock_db, mock_redis, job_id, "Something broke")

        assert mock_job.status == "failed"
        assert mock_job.error_message == "Something broke"
        mock_db.commit.assert_called_once()
        mock_publish.assert_called_once()


class TestTaskSpan:
    """Langfuse task-level span around process_document."""

    def _session_patch(self):
        p = patch("worker.tasks.AsyncSessionLocal")
        mock_session_cls = p.start()
        mock_db = AsyncMock()
        mock_session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        return p

    @pytest.mark.asyncio
    async def test_span_records_success(self, job_id, mock_redis):
        from worker.tasks import process_document

        span = MagicMock()
        session_p = self._session_patch()
        try:
            with (
                patch("app.observability.get_langfuse", return_value=MagicMock()),
                patch("app.observability.langfuse_trace", return_value=span) as mock_trace,
                patch("app.observability.langfuse_end") as mock_end,
                patch("app.observability.langfuse_flush") as mock_flush,
                patch(
                    "worker.tasks._process",
                    new_callable=AsyncMock,
                    return_value={"status": "completed", "record_id": "r1", "document_type": "invoice"},
                ),
            ):
                result = await process_document({"redis": mock_redis}, job_id)

            assert result["status"] == "completed"
            mock_trace.assert_called_once()
            assert mock_trace.call_args.kwargs["session_id"] == job_id
            output = span.update.call_args.kwargs["output"]
            assert output["status"] == "completed"
            assert output["record_id"] == "r1"
            assert "latency_ms" in output
            mock_end.assert_called_once_with(span)
            mock_flush.assert_called_once()
        finally:
            session_p.stop()

    @pytest.mark.asyncio
    async def test_span_records_permanent_failure(self, job_id, mock_redis):
        from worker.tasks import process_document

        span = MagicMock()
        session_p = self._session_patch()
        try:
            with (
                patch("app.observability.get_langfuse", return_value=MagicMock()),
                patch("app.observability.langfuse_trace", return_value=span),
                patch("app.observability.langfuse_end"),
                patch("app.observability.langfuse_flush"),
                patch("worker.tasks._process", side_effect=ValueError("bad document")),
                patch("worker.tasks._fail_job", new_callable=AsyncMock),
            ):
                result = await process_document({"redis": mock_redis}, job_id)

            assert result["status"] == "failed"
            output = span.update.call_args.kwargs["output"]
            assert output["status"] == "failed"
            assert "bad document" in output["error"]
        finally:
            session_p.stop()

    @pytest.mark.asyncio
    async def test_no_span_when_langfuse_disabled(self, job_id, mock_redis):
        from worker.tasks import process_document

        session_p = self._session_patch()
        try:
            with (
                patch("app.observability.get_langfuse", return_value=None),
                patch("app.observability.langfuse_trace") as mock_trace,
                patch(
                    "worker.tasks._process",
                    new_callable=AsyncMock,
                    return_value={"status": "completed", "record_id": "r1"},
                ),
            ):
                result = await process_document({"redis": mock_redis}, job_id)

            assert result["status"] == "completed"
            mock_trace.assert_not_called()
        finally:
            session_p.stop()

    @pytest.mark.asyncio
    async def test_tracing_failure_never_breaks_task(self, job_id, mock_redis):
        from worker.tasks import process_document

        session_p = self._session_patch()
        try:
            with (
                patch("app.observability.get_langfuse", side_effect=RuntimeError("boom")),
                patch(
                    "worker.tasks._process",
                    new_callable=AsyncMock,
                    return_value={"status": "completed", "record_id": "r1"},
                ),
            ):
                result = await process_document({"redis": mock_redis}, job_id)

            assert result["status"] == "completed"
        finally:
            session_p.stop()


def test_blank_check_stays_fast_on_a_text_full_of_open_markers():
    from worker.tasks import _has_text

    start = time.monotonic()
    assert _has_text("\n--- ATTACHMENT: x\n" * 20_000)
    assert time.monotonic() - start < 5
