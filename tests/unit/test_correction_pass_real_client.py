"""The correction pass must work with the real Instructor client, not only with mocks."""

from __future__ import annotations

import json

import anthropic
import pytest
from anthropic import DefaultAsyncHttpxClient

from app.services import claude_extractor


@pytest.mark.parametrize("model", ["claude-sonnet-4-6", "claude-sonnet-5-6"])
async def test_low_confidence_extraction_is_corrected(monkeypatch, model):
    http = __import__(DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0])
    names = []

    def answer(request):
        name = json.loads(request.content)["tools"][0]["name"]
        names.append(name)
        if name == "apply_corrections":
            tool_input = {"corrections": {"total_amount": 120.0}}
        else:
            tool_input = {"total_amount": 999.0, "extraction_confidence": 0.1}
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "content": [{"type": "tool_use", "id": "t1", "name": name, "input": tool_input}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return http.Response(200, json=body)

    def client(**kwargs):
        transport = http.MockTransport(answer)
        return anthropic.AsyncAnthropic(
            http_client=DefaultAsyncHttpxClient(transport=transport), **kwargs
        )

    monkeypatch.setattr(claude_extractor.settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(claude_extractor.settings, "extraction_models", [model])
    monkeypatch.setattr(claude_extractor, "AsyncAnthropic", client)
    result = await claude_extractor.extract("INVOICE total 120.00", "invoice")

    assert names[-1] == "apply_corrections"
    assert result.corrections_applied is True
    assert result.data["total_amount"] == 120.0


# What Claude Sonnet 5.6 answered for the damaged invoice `adv_corrupted_pdf` in the second
# recorded run (2026-12-27, requests req_011CiRntQQhDskkrHyYRh7ow and
# req_011CiRntXwdQ8Ss9UtUju9KB), tool inputs word for word.
RECORDED_FIRST = {
    "invoice_number": "INV-2024-CORRUPT",
    "vendor_name": "Damaged Doc LLC",
    "line_items": [],
    "notes": "Document appears corrupted or truncated. The total amount is partially illegible "
    '("$   .00").',
    "extraction_confidence": 0.3,
}
RECORDED_CORRECTION = {
    "corrections": {"currency": "$"},
    "reasoning": 'The total line reads "Total: $   .00", so the currency symbol is legible. It is '
    "recorded as it appears, without assuming which dollar currency it is. The total amount stays "
    "null because its leading digits are missing.",
}


@pytest.fixture
def answers(monkeypatch):
    """Extract an invoice whose two passes return the given tool inputs."""
    http = __import__(DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0])

    async def run(first, second):
        def answer(request):
            payload = json.loads(request.content)
            name = payload["tools"][0]["name"]
            tool_input = second if name == "apply_corrections" else first
            body = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": payload["model"],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "content": [{"type": "tool_use", "id": "t1", "name": name, "input": tool_input}],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
            return http.Response(200, json=body)

        def client(**_kwargs):
            transport = http.MockTransport(answer)
            return anthropic.AsyncAnthropic(
                api_key="test-key", http_client=DefaultAsyncHttpxClient(transport=transport)
            )

        monkeypatch.setattr(claude_extractor, "AsyncAnthropic", client)
        monkeypatch.setattr(claude_extractor.settings, "extraction_models", ["claude-sonnet-5-6"])
        return await claude_extractor.extract("INVOICE", "invoice")

    return run


async def test_recorded_currency_symbol_does_not_spoil_a_valid_answer(answers):
    result = await answers(RECORDED_FIRST, RECORDED_CORRECTION)
    assert result.schema_valid is True
    assert result.validation_errors == []
    assert result.corrections_applied is False
    assert result.data["currency"] is None
    assert result.data["invoice_number"] == "INV-2024-CORRUPT"
    [note] = result.review_notes
    assert "currency" in note
    assert "$" not in note  # the note names the field, never the value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total_amount", "about a hundred"),
        ("invoice_date", 20260105),
        ("vendor_name", {"name": "Acme"}),
        ("line_items", None),
        ("line_items", [{"description": "Bolt", "quantity": "two"}]),
    ],
)
async def test_only_the_rejected_change_is_dropped(answers, field, value):
    first = {"invoice_number": "INV-1", "extraction_confidence": 0.1}
    result = await answers(first, {"corrections": {field: value, "currency": "USD"}})
    assert result.schema_valid is True
    assert result.corrections_applied is True
    assert result.data["currency"] == "USD"
    assert result.data[field] == ([] if field == "line_items" else None)
    [note] = result.review_notes
    assert field in note
    assert "currency" not in note


@pytest.mark.parametrize(
    "corrections",
    [None, "currency", '{"currency": "USD"}', 5, ["currency"], [["currency", "USD"]]],
)
async def test_corrections_that_are_not_an_object_are_not_used(answers, corrections):
    first = {"invoice_number": "INV-1", "extraction_confidence": 0.1}
    result = await answers(first, {"corrections": corrections})
    assert result.schema_valid is True
    assert result.corrections_applied is False
    assert result.data["currency"] is None
    assert result.data["invoice_number"] == "INV-1"
    [note] = result.review_notes
    assert "first extraction was kept" in note


@pytest.mark.parametrize("second", [{}, {"reasoning": "All fields are right"}, {"corrections": {}}])
async def test_an_answer_with_no_corrections_needs_no_review(answers, second):
    first = {"invoice_number": "INV-1", "extraction_confidence": 0.1}
    result = await answers(first, second)
    assert result.corrections_applied is False
    assert result.schema_valid is True
    assert result.review_notes == []
