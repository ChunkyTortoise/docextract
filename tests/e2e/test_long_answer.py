"""An answer that reached the output limit must end in review, not in a failed job."""

from __future__ import annotations

import json

import anthropic

from tests.e2e.test_pipeline_real_client import _process_upload, http


def _always_cut(**_kwargs):
    def answer(request):
        payload = json.loads(request.content)
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": payload["model"],
            "stop_reason": "max_tokens",
            "stop_sequence": None,
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": payload["tools"][0]["name"],
                    "input": {"invoice_number": "INV-7", "extraction_confidence": 0.95},
                }
            ],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        return http.Response(200, json=body)

    client = anthropic.DefaultAsyncHttpxClient(transport=http.MockTransport(answer))
    return anthropic.AsyncAnthropic(api_key="test-key", http_client=client)


async def test_a_cut_answer_goes_to_review(client, inline_worker, db_session, monkeypatch):
    job, record, errors = await _process_upload(
        client, db_session, monkeypatch, "invoice", _always_cut
    )
    assert job.status == "needs_review"
    assert record.validation_status == "pending_review"
    assert any("cut off at the output limit" in error.message for error in errors)
