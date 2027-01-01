"""Upload to stored record through the real Anthropic and Instructor clients, offline.

Only HTTP is faked, so a correction or a retry behaves as it does in the worker.
"""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import pytest
from sqlalchemy import select

from app.services import claude_extractor
from tests.e2e.test_pipeline_provider_mocks import (
    INVOICE_TEXT,
    _anthropic_client,
    _classify_response,
    _gemini_client,
    _upload,
)

# The HTTP library this SDK version was built on (httpx before 1.0, httpx2 since).
http = sys.modules[anthropic.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]]

INVOICE = {
    "invoice_number": "INV-2024-00842",  # as printed in INVOICE_TEXT
    "subtotal": 100.0,
    "tax_amount": 20.0,
    "total_amount": 100.0,
}
# The document those numbers come from, with the total that adds up.
SMALL_INVOICE_TEXT = """INVOICE
Invoice Number: INV-2024-00842
Subtotal: 100.00
Tax: 20.00
Total Due: 120.00
"""
ORDER = {"po_number": "PO-1", "line_items": [{"description": "Bolt", "quantity": 2}]}


def _client_class(first: dict, corrections: dict | None = None, stop_reason: str = "tool_use"):
    """An AsyncAnthropic whose API answers pass 1 with *first*, pass 2 with *corrections*.

    *stop_reason* is how pass 2 ended.
    """

    def answer(request):
        payload = json.loads(request.content)
        name = payload["tools"][0]["name"]
        tool_input = {"corrections": corrections} if name == "apply_corrections" else first
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": payload["model"],
            "stop_reason": stop_reason if name == "apply_corrections" else "tool_use",
            "stop_sequence": None,
            "content": [{"type": "tool_use", "id": "t1", "name": name, "input": tool_input}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return http.Response(200, json=body)

    def build(**_kwargs):
        client = anthropic.DefaultAsyncHttpxClient(transport=http.MockTransport(answer))
        return anthropic.AsyncAnthropic(api_key="test-key", http_client=client)

    return build


def _embedder():
    """One vector for each piece it is sent: a long document has several."""
    client = _gemini_client()
    [vector] = client.aio.models.embed_content.return_value.embeddings

    async def embed_content(*, contents, **_kwargs):
        return SimpleNamespace(embeddings=[vector] * len(contents))

    client.aio.models.embed_content.side_effect = embed_content
    return client


async def _process_upload(
    client, db_session, monkeypatch, doc_type, client_class, text=INVOICE_TEXT
):
    from app.models.job import ExtractionJob
    from app.models.record import ExtractedRecord
    from app.models.validation_error import ValidationError

    monkeypatch.setattr(claude_extractor, "AsyncAnthropic", client_class)
    classify = _anthropic_client(_classify_response(doc_type))
    with (
        patch("app.services.classifier.AsyncAnthropic", return_value=classify),
        patch("app.services.embedder._get_client", return_value=_embedder()),
    ):
        job_id = await _upload(client, text)
    job = (
        await db_session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
    ).scalar_one()
    record = (
        await db_session.execute(select(ExtractedRecord).where(ExtractedRecord.job_id == job.id))
    ).scalar_one()
    errors = (
        (
            await db_session.execute(
                select(ValidationError).where(ValidationError.record_id == record.id)
            )
        )
        .scalars()
        .all()
    )
    return job, record, errors


@pytest.mark.parametrize(
    ("doc_type", "first", "corrections"),
    [
        ("invoice", INVOICE, {"total_amount": "$1,200.00"}),
        ("purchase_order", ORDER, {"line_items": ["2 x Bolt"]}),
        ("bank_statement", {"account_number": "1"}, {"opening_balance": 1.0, "closing_balance": [2]}),
    ],
)
async def test_correction_with_a_wrong_type_goes_to_review(
    client, inline_worker, db_session, monkeypatch, doc_type, first, corrections
):
    api = _client_class(first | {"extraction_confidence": 0.1}, corrections)
    job, record, errors = await _process_upload(client, db_session, monkeypatch, doc_type, api)
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    rules = {e.rule_name for e in errors}
    assert "CORRECTION_NOT_APPLIED" in rules
    assert "SCHEMA_VALIDATION_FAILED" not in rules
    for name in first:  # nothing the first pass read is lost
        assert record.extracted_data[name]


async def test_number_corrected_as_text_is_stored_as_a_number(
    client, inline_worker, db_session, monkeypatch
):
    api = _client_class(INVOICE | {"extraction_confidence": 0.75}, {"total_amount": "120.00"})
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", api, SMALL_INVOICE_TEXT
    )
    assert record.extracted_data["total_amount"] == 120.0
    assert job.status == "completed"
    assert errors == []


async def test_total_changed_to_the_net_amount_due_goes_to_review(
    client, inline_worker, db_session, monkeypatch
):
    first = {
        "invoice_number": "INV-2024-00842",
        "subtotal": 986.0,
        "discount_amount": 174.0,
        "total_amount": 1160.0,
        "extraction_confidence": 0.95,
    }
    text = (
        "INVOICE\nInvoice Number: INV-2024-00842\nAgency Commission\n$174.00\n\n$986.00\n"
        "Net Amount Due\n\nGross Total\n$1,160.00\n"
    )
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", _client_class(first), text
    )
    assert record.extracted_data["total_amount"] == 986.0
    assert record.extracted_data["subtotal"] == 1160.0
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert "net amount due" in record.review_reason
    assert [e.rule_name for e in errors] == ["AMOUNT_CORRECTED"]


async def test_output_that_never_validates_is_stored_for_review(
    client, inline_worker, db_session, monkeypatch
):
    api = _client_class({"total_amount": "secret words", "extraction_confidence": 0.9})
    job, record, errors = await _process_upload(client, db_session, monkeypatch, "invoice", api)
    assert job.status == "needs_review"
    assert record.extracted_data == {}
    [message] = [e.message for e in errors if e.rule_name == "SCHEMA_VALIDATION_FAILED"]
    assert "retry exhausted after 4 attempts" in message
    assert "secret words" not in message


DATED = [
    ("invoice", {"invoice_number": "INV-1", "due_date": "2026-02-05"}, "invoice_date"),
    ("invoice", {"invoice_number": "INV-1", "invoice_date": "2026-01-05"}, "due_date"),
    ("identity_document", {"document_number": "1", "expiry_date": "2030-01-01"}, "issue_date"),
    ("purchase_order", {"po_number": "PO-1", "order_date": "2026-01-01"}, "delivery_date"),
    ("medical_record", {"mrn": "1", "patient_name": "A"}, "visit_date"),
]


@pytest.mark.parametrize("value", [{"value": "2020-01-01"}, ["2020-01-01"], 20200101, 5.5, True])
@pytest.mark.parametrize(("doc_type", "first", "field"), DATED)
async def test_date_corrected_with_a_wrong_type_goes_to_review(
    client, inline_worker, db_session, monkeypatch, doc_type, first, field, value
):
    # 0.75 starts the correction pass and is too high to cause a review by itself.
    api = _client_class(first | {"extraction_confidence": 0.75}, {field: value})
    job, record, errors = await _process_upload(client, db_session, monkeypatch, doc_type, api)
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert record.extracted_data[field] is None
    assert [e.message for e in errors if e.rule_name == "CORRECTION_NOT_APPLIED"]
    assert "SCHEMA_VALIDATION_FAILED" not in {e.rule_name for e in errors}


ROWS = [{"description": f"Bolt {i}", "quantity": 1.0, "sku": None} for i in range(80)]


@pytest.mark.parametrize(
    ("corrections", "stop_reason"),
    [
        ({"line_items": ROWS[:60]}, "tool_use"),
        ({"line_items": ROWS[:60]}, "max_tokens"),
        ({"line_items": [{"item": "Bolt", "qty": 1}] * 80}, "tool_use"),
    ],
)
async def test_correction_that_loses_rows_keeps_them_and_goes_to_review(
    client, inline_worker, db_session, monkeypatch, corrections, stop_reason
):
    first = INVOICE | {"total_amount": 120.0, "line_items": ROWS, "extraction_confidence": 0.75}
    api = _client_class(first, corrections, stop_reason)
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", api, SMALL_INVOICE_TEXT
    )
    stored = [row["description"] for row in record.extracted_data["line_items"]]
    assert stored == [row["description"] for row in ROWS]
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert "correction" in record.review_reason
    assert [e.rule_name for e in errors] == ["CORRECTION_NOT_APPLIED"]


async def test_correction_that_keeps_every_row_needs_no_review(
    client, inline_worker, db_session, monkeypatch
):
    first = INVOICE | {"total_amount": 120.0, "line_items": ROWS, "extraction_confidence": 0.75}
    corrected = [row | {"quantity": 2.0} for row in ROWS]
    api = _client_class(first, {"line_items": corrected})
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", api, SMALL_INVOICE_TEXT
    )
    assert [row["quantity"] for row in record.extracted_data["line_items"]] == [2.0] * 80
    assert job.status == "completed"
    assert errors == []


async def test_document_with_no_type_goes_to_review_without_an_extraction_call(
    client, inline_worker, db_session, monkeypatch
):
    calls = []

    def no_call(**_kwargs):
        calls.append(1)
        raise AssertionError("no schema, so there is nothing to ask the model for")

    job, record, errors = await _process_upload(client, db_session, monkeypatch, "unknown", no_call)
    assert calls == []
    assert job.status == "needs_review"
    assert record.document_type == "unknown"
    assert record.validation_status == "pending_review"
    assert record.extracted_data.get("invoice_number") is None
    assert "INV-2024-00842" in record.raw_text
    assert "Document type not recognized" in record.review_reason
    assert [(e.rule_name, e.message) for e in errors] == [
        ("DOCUMENT_TYPE_UNKNOWN", "No fields were extracted: no schema for document type 'unknown'")
    ]


async def _run_job_with_classifier(client, inline_worker, db_session, test_redis, answer):
    """The whole job, not only the pipeline: failing it is the job's part."""
    from app.models.job import ExtractionJob
    from app.models.record import ExtractedRecord
    from worker.tasks import process_document

    def build(**_kwargs):
        transport = http.MockTransport(answer)
        return anthropic.AsyncAnthropic(
            api_key="test-key",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(transport=transport),
        )

    async def run_job(_function, job_id, **_kwargs):
        return await process_document({"redis": test_redis}, job_id)

    inline_worker.enqueue_job.side_effect = run_job
    with (
        patch("app.services.classifier.AsyncAnthropic", build),
        patch("app.services.embedder._get_client", return_value=_gemini_client()),
        patch("worker.tasks.AsyncSessionLocal", return_value=nullcontext(db_session)),
    ):
        job_id = await _upload(client, INVOICE_TEXT)
    job = (
        await db_session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
    ).scalar_one()
    records = (
        (await db_session.execute(select(ExtractedRecord).where(ExtractedRecord.job_id == job.id)))
        .scalars()
        .all()
    )
    return job, records


@pytest.mark.parametrize("status", [401, 404, 500])
async def test_classification_api_error_fails_the_job_and_stores_no_record(
    client, inline_worker, db_session, test_redis, status
):
    def answer(_request):
        error = {"type": "error", "error": {"type": "api_error", "message": "provider says no"}}
        return http.Response(status, json=error)

    job, records = await _run_job_with_classifier(
        client, inline_worker, db_session, test_redis, answer
    )
    assert job.status == "failed"
    assert ("All models unavailable" if status == 500 else "provider says no") in job.error_message
    assert records == []


async def test_broken_classify_prompt_fails_the_job_instead_of_queueing_a_review(
    client, inline_worker, db_session, test_redis, monkeypatch
):
    from app.services import classifier

    calls = []

    def answer(request):
        calls.append(request)
        return http.Response(500)

    # An example with single braces, which str.format() reads as a field name.
    broken = SimpleNamespace(
        classify_prompt='Answer like {"document_type": "invoice"}: {text}',
        params=classifier.prompt_config.params,
    )
    monkeypatch.setattr(classifier, "prompt_config", broken)
    job, records = await _run_job_with_classifier(
        client, inline_worker, db_session, test_redis, answer
    )
    assert calls == []
    assert job.status == "failed"
    assert "document_type" in job.error_message
    assert records == []


@pytest.mark.parametrize("confidence", [None, "low", "nan"])
async def test_unreadable_classifier_confidence_goes_to_review(
    client, inline_worker, db_session, test_redis, confidence
):
    def answer(request):
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": json.loads(request.content)["model"],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "classify_document",
                    "input": {"document_type": "invoice", "confidence": confidence},
                }
            ],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return http.Response(200, json=body)

    job, records = await _run_job_with_classifier(
        client, inline_worker, db_session, test_redis, answer
    )
    assert job.status == "needs_review"
    assert [record.document_type for record in records] == ["unknown"]
