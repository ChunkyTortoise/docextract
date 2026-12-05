"""Full pipeline, offline: upload -> worker pipeline -> stored record.

Everything in this repository runs for real (FastAPI route, auth, storage, parser,
classifier, two-pass extractor, validator, record and embedding writes, job status
transitions, SQL). Only the external provider responses are mocked: the Anthropic
Messages API (classify, extract) and the Gemini embedding call. No marker: this runs in
the default no-key suite, unlike the paid `e2e` tests next to it.
"""

from __future__ import annotations

import io
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

INVOICE_TEXT = """INVOICE
Invoice Number: INV-2024-00842
Invoice Date: 2024-03-15
Vendor: Acme Supplies Inc.
Bill To: GlobalTech Solutions LLC
Subtotal: 100.00
Tax: 10.00
Total Due: 110.00
Currency: USD
"""

EXTRACTED = {
    "invoice_number": "INV-2024-00842",
    "invoice_date": "2024-03-15",
    "vendor_name": "Acme Supplies Inc.",
    "customer_name": "GlobalTech Solutions LLC",
    "subtotal": 100.0,
    "tax_amount": 10.0,
    "total_amount": 110.0,
    "currency": "USD",
}


def _classify_response(doc_type: str = "invoice", confidence: float = 0.96) -> MagicMock:
    block = MagicMock()
    block.type = "tool_use"
    block.name = "classify_document"
    block.input = {"document_type": doc_type, "confidence": confidence, "reasoning": "mock"}
    response = MagicMock()
    response.content = [block]
    response.usage = MagicMock(input_tokens=50, output_tokens=10)
    return response


def _extract_response(data: dict, confidence: float) -> MagicMock:
    block = MagicMock()
    block.type = "text"
    block.text = json.dumps({**data, "_confidence": confidence})
    response = MagicMock()
    response.content = [block]
    response.usage = MagicMock(input_tokens=400, output_tokens=120)
    return response


def _anthropic_client(*responses: MagicMock) -> MagicMock:
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=list(responses))
    return client


def _gemini_client() -> MagicMock:
    embedding = MagicMock()
    embedding.values = [0.01] * 768
    result = MagicMock()
    result.embeddings = [embedding]
    client = MagicMock()
    client.aio.models.embed_content = AsyncMock(return_value=result)
    return client


@pytest.fixture(autouse=True)
def _bypass_instructor(monkeypatch):
    """Provider boundary only: make instructor a pass-through so the mock client is used."""
    import instructor

    monkeypatch.setattr(instructor, "from_anthropic", lambda client, **kw: client)


async def _upload(client, text: str) -> str:
    with (
        patch("app.api.documents.detect_mime_type", return_value="text/plain"),
        patch("app.api.documents.is_allowed_mime_type", return_value=True),
    ):
        response = await client.post(
            "/api/v1/documents/upload",
            files={"file": ("invoice.txt", io.BytesIO(text.encode()), "text/plain")},
        )
    assert response.status_code == 202, response.text
    return response.json()["job_id"]


@pytest.mark.asyncio
async def test_upload_to_stored_record_with_only_providers_mocked(client, inline_worker, db_session):
    from app.models.embedding import DocumentEmbedding
    from app.models.job import ExtractionJob
    from app.models.record import ExtractedRecord

    classify_client = _anthropic_client(_classify_response())
    extract_client = _anthropic_client(_extract_response(EXTRACTED, confidence=0.95))
    gemini = _gemini_client()

    with (
        patch("app.services.classifier.AsyncAnthropic", return_value=classify_client),
        patch("app.services.claude_extractor.AsyncAnthropic", return_value=extract_client),
        patch("app.services.embedder._get_client", return_value=gemini),
    ):
        job_id = await _upload(client, INVOICE_TEXT)

    job = (await db_session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))).scalar_one()
    assert job.status in ("completed", "needs_review"), job.error_message
    assert job.document_type_detected == "invoice"

    record = (
        await db_session.execute(select(ExtractedRecord).where(ExtractedRecord.job_id == job.id))
    ).scalar_one()
    assert record.document_type == "invoice"
    assert record.extracted_data["invoice_number"] == "INV-2024-00842"
    assert record.extracted_data["total_amount"] == 110.0
    assert "_confidence" not in record.extracted_data
    assert record.confidence_score == pytest.approx(0.95)

    embedding = (
        await db_session.execute(
            select(DocumentEmbedding).where(DocumentEmbedding.record_id == record.id)
        )
    ).scalar_one()
    assert "INV-2024-00842" in embedding.content_text

    # One call per provider stage, and nothing else reached a provider.
    assert classify_client.messages.create.await_count == 1
    assert extract_client.messages.create.await_count == 1  # high confidence: no pass 2
    gemini.aio.models.embed_content.assert_awaited_once()

    # The record is readable through the public API.
    api_record = await client.get(f"/api/v1/jobs/{job_id}/record")
    assert api_record.status_code == 200
    assert api_record.json()["extracted_data"]["vendor_name"] == "Acme Supplies Inc."


@pytest.mark.asyncio
async def test_low_confidence_triggers_the_correction_pass(client, inline_worker, db_session):
    from app.models.record import ExtractedRecord

    classify_client = _anthropic_client(_classify_response())
    correction_block = MagicMock()
    correction_block.type = "tool_use"
    correction_block.name = "apply_corrections"
    correction_block.input = {"corrections": {"vendor_name": "Acme Supplies Inc."}}
    correction = MagicMock()
    correction.content = [correction_block]
    correction.usage = MagicMock(input_tokens=300, output_tokens=60)
    low = {**EXTRACTED, "vendor_name": "Acme Suplies"}
    extract_client = _anthropic_client(_extract_response(low, confidence=0.4), correction)

    with (
        patch("app.services.classifier.AsyncAnthropic", return_value=classify_client),
        patch("app.services.claude_extractor.AsyncAnthropic", return_value=extract_client),
        patch("app.services.embedder._get_client", return_value=_gemini_client()),
    ):
        job_id = await _upload(client, INVOICE_TEXT)

    assert extract_client.messages.create.await_count == 2  # pass 1 + correction
    record = (
        await db_session.execute(
            select(ExtractedRecord).where(ExtractedRecord.job_id == job_id)
        )
    ).scalar_one()
    assert record.extracted_data["vendor_name"] == "Acme Supplies Inc."
