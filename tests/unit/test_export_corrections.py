"""The JSON export must carry what the reviewer corrected."""

from __future__ import annotations

import uuid

from app.config import settings
from app.models.record import ExtractedRecord


async def _add_record(db_session, **fields) -> str:
    record_id = str(uuid.uuid4())
    db_session.add(
        ExtractedRecord(
            id=record_id,
            job_id=str(uuid.uuid4()),
            document_id=str(uuid.uuid4()),
            document_type="invoice",
            confidence_score=0.5,
            needs_review=True,
            validation_status="pending_review",
            **fields,
        )
    )
    await db_session.commit()
    return record_id


async def _export_one(client, record_id: str) -> dict:
    response = await client.get("/api/v1/records/export", params={"format": "json"})
    assert response.status_code == 200
    return next(row for row in response.json() if row["id"] == record_id)


async def test_export_lays_reviewer_corrections_over_the_extraction(client, db_session):
    record_id = await _add_record(
        db_session,
        extracted_data={"invoice_number": "INV-1", "total_amount": 100.0, "line_items": [1, 2]},
    )
    review = await client.patch(
        f"/api/v1/records/{record_id}/review",
        json={"decision": "approve", "corrections": {"total_amount": 110.0, "line_items": [3]}},
    )
    assert review.status_code == 200

    row = await _export_one(client, record_id)

    assert row["extracted_data"] == {
        "invoice_number": "INV-1",
        "total_amount": 110.0,
        "line_items": [3],
    }
    assert row["validation_status"] == "approved"


async def test_corrections_typed_as_text_keep_the_type_of_their_field(client, db_session):
    """The review page sends every edited field as a string."""
    record_id = await _add_record(
        db_session,
        extracted_data={"invoice_number": "INV-1", "subtotal": 100.0, "tax_amount": None},
        corrected_data={
            "invoice_number": "42",
            "subtotal": "110.50",
            "tax_amount": "9",
            "total_amount": "about 120",
            "discount_amount": "nan",
            "not_in_the_schema": "7",
        },
    )

    row = await _export_one(client, record_id)

    assert row["extracted_data"] == {
        "invoice_number": "42",
        "subtotal": 110.5,
        "tax_amount": 9.0,
        "total_amount": "about 120",  # not a number, so shown as the reviewer wrote it
        "discount_amount": "nan",  # NaN is not valid JSON
        "not_in_the_schema": "7",
    }


async def test_export_redacts_corrected_values(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)
    record_id = await _add_record(
        db_session,
        extracted_data={"contact": "none"},
        corrected_data={"contact": "jane.doe@example.com"},
    )

    row = await _export_one(client, record_id)

    assert row["extracted_data"]["contact"] != "none"
    assert "jane.doe@example.com" not in row["extracted_data"]["contact"]
