"""Every API read of a record must carry what the reviewer corrected."""

from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.models.job import ExtractionJob
from app.models.record import ExtractedRecord

ORIGINAL = {
    "invoice_number": "INV-1",
    "vendor_name": "Acme",
    "due_date": "2026-01-01",
    "subtotal": 100.0,
    "total_amount": 100.0,
    "line_items": [{"description": "old"}],
}
CORRECTIONS = {
    "due_date": "2026-02-01",
    "subtotal": "110.50",  # the review page sends text
    "total_amount": None,  # cleared by the reviewer
    "line_items": [{"description": "new"}],
}
CORRECTED = {
    "invoice_number": "INV-1",
    "vendor_name": "Acme",
    "due_date": "2026-02-01",
    "subtotal": 110.5,
    "total_amount": None,
    "line_items": [{"description": "new"}],
}
READS = ["list", "search", "job_record", "record"]


async def _add(db_session, extracted_data, corrected_data=None) -> tuple[str, str]:
    record_id, job_id, document_id = (str(uuid.uuid4()) for _ in range(3))
    db_session.add(
        ExtractionJob(id=job_id, document_id=document_id, status="completed", priority="standard")
    )
    db_session.add(
        ExtractedRecord(
            id=record_id,
            job_id=job_id,
            document_id=document_id,
            document_type="invoice",
            extracted_data=extracted_data,
            corrected_data=corrected_data,
            raw_text=f"zebra{record_id[:8]} invoice",
            confidence_score=0.5,
            needs_review=True,
            validation_status="pending_review",
        )
    )
    # Unrelated text, so that BM25 gives the word in the record above a weight.
    for _ in range(2):
        db_session.add(
            ExtractedRecord(
                id=str(uuid.uuid4()),
                job_id=str(uuid.uuid4()),
                document_id=str(uuid.uuid4()),
                document_type="receipt",
                extracted_data={},
                raw_text="unrelated words",
                confidence_score=0.5,
            )
        )
    await db_session.commit()
    return record_id, job_id


async def _read(client, how: str, record_id: str, job_id: str) -> dict:
    if how == "list":
        response = await client.get("/api/v1/records", params={"page_size": 100})
    elif how == "search":
        response = await client.get(
            "/api/v1/records/search", params={"q": f"zebra{record_id[:8]}", "mode": "bm25"}
        )
    elif how == "job_record":
        response = await client.get(f"/api/v1/jobs/{job_id}/record")
    else:
        response = await client.get(f"/api/v1/records/{record_id}")
    assert response.status_code == 200
    body = response.json()
    if how == "list":
        return next(item for item in body["items"] if item["id"] == record_id)
    if how == "search":
        return next(hit["record"] for hit in body if hit["record"]["id"] == record_id)
    return body


@pytest.mark.parametrize("how", READS)
async def test_read_gives_corrected_values_and_keeps_the_original(client, db_session, how):
    record_id, job_id = await _add(db_session, ORIGINAL)
    review = await client.patch(
        f"/api/v1/records/{record_id}/review",
        json={"decision": "approve", "corrections": CORRECTIONS},
    )
    assert review.status_code == 200

    body = await _read(client, how, record_id, job_id)

    assert body["extracted_data"] == CORRECTED
    assert body["original_data"] == ORIGINAL
    assert body["corrected_data"] == CORRECTIONS
    stored = await db_session.get(ExtractedRecord, record_id, populate_existing=True)
    assert stored.extracted_data == ORIGINAL
    assert stored.corrected_data == CORRECTIONS


@pytest.mark.parametrize("how", READS)
async def test_read_gives_the_value_from_the_review_queue(client, db_session, how):
    record_id, job_id = await _add(db_session, ORIGINAL)
    review = await client.post(
        f"/api/v1/review/items/{record_id}/correct",
        json={"corrections": {"vendor_name": "Acme Ltd"}},
    )
    assert review.status_code == 200

    body = await _read(client, how, record_id, job_id)

    assert body["extracted_data"] == {**ORIGINAL, "vendor_name": "Acme Ltd"}


@pytest.mark.parametrize("how", READS)
async def test_read_of_an_uncorrected_record_is_unchanged(client, db_session, how):
    record_id, job_id = await _add(db_session, ORIGINAL)

    body = await _read(client, how, record_id, job_id)

    assert body["extracted_data"] == ORIGINAL
    assert body["original_data"] is None
    assert body["corrected_data"] is None


@pytest.mark.parametrize("how", [*READS, "export"])
async def test_corrected_values_are_redacted(client, db_session, monkeypatch, how):
    """Corrections saved while redaction was off are still redacted when it is on."""
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)
    record_id, job_id = await _add(
        db_session,
        {"vendor_name": "none", "total_amount": 1.0},
        # total_amount is a number field: reading it as a number must not skip redaction.
        {"vendor_name": "jane.doe@example.com", "total_amount": "4111111111111111"},
    )

    if how == "export":
        response = await client.get("/api/v1/records/export", params={"format": "json"})
        body = next(row for row in response.json() if row["id"] == record_id)
    else:
        body = await _read(client, how, record_id, job_id)

    assert body["extracted_data"] == {"vendor_name": "[EMAIL]", "total_amount": "[CC]"}
    text = str(body)
    assert "jane.doe@example.com" not in text
    assert "4111111111111111" not in text


@pytest.mark.parametrize("how", READS)
async def test_review_reason_is_redacted(client, db_session, monkeypatch, how):
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)
    record_id, job_id = await _add(db_session, {"vendor_name": "Acme"})
    record = await db_session.get(ExtractedRecord, record_id)
    record.review_reason = "vendor jane.doe@example.com not in the text"
    await db_session.commit()

    body = await _read(client, how, record_id, job_id)

    assert body["review_reason"] == "vendor [EMAIL] not in the text"
