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
