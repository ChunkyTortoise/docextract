"""The document type a caller picks at upload is checked and saved on the job."""
from __future__ import annotations

import io
import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.models.job import ExtractionJob
from app.schemas.document_types import DOCUMENT_TYPE_MAP


async def _upload(client: AsyncClient, document_type: str):
    with (
        patch("app.api.documents.detect_mime_type", return_value="application/pdf"),
        patch("app.api.documents.is_allowed_mime_type", return_value=True),
    ):
        return await client.post(
            "/api/v1/documents/upload",
            files={"file": ("test.pdf", io.BytesIO(uuid.uuid4().bytes), "application/pdf")},
            data={"document_type_override": document_type},
        )


async def _saved_type(db_session, job_id: str) -> str | None:
    table = ExtractionJob.__table__
    result = await db_session.execute(
        select(table.c.document_type_override).where(table.c.id == job_id)
    )
    return result.scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent", "saved"),
    [
        *((name.value, name.value) for name in DOCUMENT_TYPE_MAP),
        ("Purchase Order", "purchase_order"),
        (" RECEIPT ", "receipt"),
        ("", None),
        ("   ", None),
    ],
)
async def test_known_or_blank_type_is_saved(client, db_session, sent, saved):
    response = await _upload(client, sent)

    assert response.status_code == 202
    assert await _saved_type(db_session, response.json()["job_id"]) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", ["tax_form", "unknown", "x" * 5000, "invoice\x00", "invoice,receipt"])
async def test_unrecognized_type_is_refused_and_nothing_is_saved(
    client, db_session, fake_arq_pool, sent
):
    count = select(func.count()).select_from(ExtractionJob.__table__)
    before = (await db_session.execute(count)).scalar_one()

    response = await _upload(client, sent)

    assert response.status_code == 422
    assert "bank_statement, identity_document, invoice" in response.json()["detail"]
    assert (await db_session.execute(count)).scalar_one() == before
    fake_arq_pool.enqueue_job.assert_not_awaited()
