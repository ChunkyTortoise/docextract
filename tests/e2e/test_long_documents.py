"""A document that was not read to the end must not be stored as passed."""

from __future__ import annotations

import json
from unittest.mock import patch

import anthropic
import fitz
import pytest

from app.config import settings
from app.schemas.document_types import DOCUMENT_TYPE_MAP
from app.services import claude_extractor
from app.services.pdf_extractor import ExtractedContent, extract_pdf
from tests.e2e.test_pipeline_real_client import _client_class, _process_upload, http

LIMIT = claude_extractor.prompt_config.params.extract_text_limit
TOTAL_LINE = "Total Due: 4321.00"
HEADER = (
    "INVOICE\nInvoice Number: INV-7\nVendor: Acme Supplies Inc.\nBill To: GlobalTech\n"
    "Invoice Date: 2024-03-15\n"
)


def _invoice_text(total_at: int) -> str:
    """An invoice whose only total starts at character *total_at*."""
    row = "Bolt, box of 100, see the attached delivery note for details\n"
    body = (HEADER + row * (total_at // len(row) + 1))[: total_at - 1] + "\n"
    return body + TOTAL_LINE + "\n"


def _reads_what_it_is_sent(seen: list[str]):
    """A model that reports the total only when the request contains it."""

    def answer(request):
        payload = json.loads(request.content)
        sent = json.dumps(payload["messages"])
        seen.append(sent)
        found = {
            "invoice_number": "INV-7",
            "vendor_name": "Acme Supplies Inc.",
            "customer_name": "GlobalTech",
            "invoice_date": "2024-03-15",
            "total_amount": 4321.0 if TOTAL_LINE in sent else None,
            "extraction_confidence": 0.95,
        }
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": payload["model"],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": payload["tools"][0]["name"],
                    "input": found,
                }
            ],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return http.Response(200, json=body)

    def build(**_kwargs):
        client = anthropic.DefaultAsyncHttpxClient(transport=http.MockTransport(answer))
        return anthropic.AsyncAnthropic(api_key="test-key", http_client=client)

    return build


async def test_invoice_with_its_only_total_past_the_limit_goes_to_review(
    client, inline_worker, db_session, monkeypatch
):
    text = _invoice_text(total_at=LIMIT + 1)
    seen: list[str] = []
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", _reads_what_it_is_sent(seen), text
    )
    assert len(seen) == 1  # the model is sure of itself, so there is no correction pass
    assert TOTAL_LINE not in seen[0]
    assert record.extracted_data["total_amount"] is None
    assert record.validation_status == "pending_review"
    assert job.status == "needs_review"
    reason = f"Only the first {LIMIT:,} of {len(text):,} characters were read"
    assert reason in record.review_reason
    by_rule = {e.rule_name: e for e in errors}
    assert len(errors) == 2 and set(by_rule) == {"MISSING_REQUIRED", "DOCUMENT_CUT"}
    assert by_rule["MISSING_REQUIRED"].field_name == "total_amount"
    assert reason in by_rule["DOCUMENT_CUT"].message

    api_record = (await client.get(f"/api/v1/jobs/{job.id}/record")).json()
    assert reason in api_record["review_reason"]


async def test_cut_alone_starts_a_review_when_every_value_was_read(
    client, inline_worker, db_session, monkeypatch
):
    """The total is before the limit, so no other rule has anything to report."""
    text = HEADER + TOTAL_LINE + "\n" + "Terms and conditions apply.\n" * (LIMIT // 20)
    assert len(text) > LIMIT
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", _reads_what_it_is_sent([]), text
    )
    assert record.extracted_data["total_amount"] == 4321.0
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert [e.rule_name for e in errors] == ["DOCUMENT_CUT"]


async def test_invoice_that_ends_at_the_limit_needs_no_review(
    client, inline_worker, db_session, monkeypatch
):
    text = _invoice_text(total_at=LIMIT - len(TOTAL_LINE))
    assert text[LIMIT:] == "\n"  # blank text past the limit is not a loss
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", _reads_what_it_is_sent([]), text
    )
    assert record.extracted_data["total_amount"] == 4321.0
    assert record.validation_status == "passed"
    assert job.status == "completed"
    assert errors == []


async def test_cut_document_whose_answer_never_validates_keeps_both_reasons(
    client, inline_worker, db_session, monkeypatch
):
    api = _client_class({"total_amount": "not a number", "extraction_confidence": 0.9})
    text = _invoice_text(total_at=LIMIT + 1)
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", api, text
    )
    assert job.status == "needs_review"
    assert "failed schema validation" in record.review_reason
    assert "Only the first" in record.review_reason
    assert {e.rule_name for e in errors} == {"SCHEMA_VALIDATION_FAILED", "DOCUMENT_CUT"}


async def test_cut_document_with_a_refused_correction_records_each_under_its_own_rule(
    client, inline_worker, db_session, monkeypatch
):
    first = {"invoice_number": "INV-7", "total_amount": 10.0, "extraction_confidence": 0.75}
    api = _client_class(first, {"total_amount": "$1,200.00"})
    text = _invoice_text(total_at=LIMIT + 1)
    _job, _record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", api, text
    )
    by_rule = {e.rule_name: e.message for e in errors if e.field_name == "extraction_output"}
    assert set(by_rule) == {"DOCUMENT_CUT", "CORRECTION_NOT_APPLIED"}
    assert "characters were read" in by_rule["DOCUMENT_CUT"]
    assert "total_amount" in by_rule["CORRECTION_NOT_APPLIED"]


async def test_pdf_over_the_page_limit_goes_to_review(
    client, inline_worker, db_session, monkeypatch
):
    text = HEADER + TOTAL_LINE
    parsed = ExtractedContent(
        text=text,
        metadata={"page_count": 100, "total_pages_in_pdf": 130, "truncated": True},
        page_count=1,
    )
    with patch("worker.tasks.run_parse_subprocess", return_value=parsed):
        job, record, errors = await _process_upload(
            client, db_session, monkeypatch, "invoice", _reads_what_it_is_sent([]), text
        )
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert "Only the first 100 of 130 pages were read" in record.review_reason
    assert [e.rule_name for e in errors] == ["DOCUMENT_CUT"]


async def test_page_whose_image_was_not_read_goes_to_review(
    client, inline_worker, db_session, monkeypatch
):
    """A typed page over a scan that did not fit the render budget."""
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 50, 50), False)
    page.insert_image(page.rect, stream=image.tobytes("png"), keep_proportion=False)
    text = HEADER + TOTAL_LINE
    for i, line in enumerate(text.splitlines()):
        page.insert_text((50, 60 + i * 14), line)
    monkeypatch.setattr(settings, "parser_max_document_pixels", 1000)
    parsed = extract_pdf(doc.tobytes())

    with patch("worker.tasks.run_parse_subprocess", return_value=parsed):
        job, record, errors = await _process_upload(
            client, db_session, monkeypatch, "invoice", _reads_what_it_is_sent([]), text
        )
    assert record.extracted_data["total_amount"] == 4321.0
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert "image on page 1 was not read" in record.review_reason
    assert [e.rule_name for e in errors] == ["DOCUMENT_CUT"]


@pytest.mark.parametrize("doc_type", sorted(DOCUMENT_TYPE_MAP))
async def test_every_document_type_reports_the_cut(monkeypatch, doc_type):
    monkeypatch.setattr(claude_extractor, "AsyncAnthropic", _client_class(
        {"extraction_confidence": 0.99}
    ))
    result = await claude_extractor.extract("x" * (LIMIT + 1), doc_type)
    assert result.review_notes == result.cut_notes
    assert len(result.cut_notes) == 1
