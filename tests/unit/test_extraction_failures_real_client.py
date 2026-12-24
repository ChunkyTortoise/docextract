"""Failure handling with the real Instructor client on a fake transport."""

from __future__ import annotations

import json
import sys

import anthropic
import pytest

from app.services import claude_extractor
from app.services.prompt_config import config as prompt_config

# The HTTP library this SDK version was built on (httpx before 1.0, httpx2 since).
http = sys.modules[anthropic.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]]


@pytest.fixture
def use_api(monkeypatch):
    """Route the extractor to a function that answers each request payload."""

    def install(answer):
        def client(**_kwargs):
            transport = http.MockTransport(lambda r: answer(json.loads(r.content)))
            return anthropic.AsyncAnthropic(
                api_key="test-key",
                max_retries=0,
                http_client=anthropic.DefaultAsyncHttpxClient(transport=transport),
            )

        monkeypatch.setattr(claude_extractor, "AsyncAnthropic", client)
        monkeypatch.setattr(claude_extractor.settings, "extraction_models", ["claude-sonnet-4-6"])

    return install


def tool_answer(payload, tool_input):
    name = payload["tools"][0]["name"]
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


@pytest.mark.parametrize("extract_limit", [None, 12000])
async def test_correction_sees_all_the_text_that_extraction_saw(
    use_api, monkeypatch, extract_limit
):
    """A corrected list replaces the whole list, so a shorter view would drop rows."""
    if extract_limit:
        monkeypatch.setattr(prompt_config.params, "extract_text_limit", extract_limit)
    limit = prompt_config.params.extract_text_limit
    text = "\n".join(f"row {i:05d} Bolt 1 x 1.00" for i in range(2000))
    last_row_read = text[:limit].splitlines()[-2]
    prompts = []

    def answer(payload):
        prompts.append(json.dumps(payload["messages"]))
        if payload["tools"][0]["name"] == "apply_corrections":
            return tool_answer(payload, {"corrections": {}})
        return tool_answer(payload, {"extraction_confidence": 0.1})

    use_api(answer)
    await claude_extractor.extract(text, "invoice")

    assert len(prompts) == 2
    assert last_row_read in prompts[0]
    assert last_row_read in prompts[1]


async def test_output_that_never_validates_is_returned_as_invalid(use_api):
    use_api(lambda payload: tool_answer(payload, {"extraction_confidence": 7}))
    result = await claude_extractor.extract("INVOICE", "invoice")
    assert result.schema_valid is False
    assert result.data == {}
    assert "retry exhausted after 4 attempts" in result.validation_errors[0]


@pytest.mark.parametrize("bad_answers_first", [0, 1])
async def test_api_error_is_not_reported_as_invalid_output(use_api, bad_answers_first):
    """Instructor raises the same class for an API error, and an outage must fail the job."""
    seen = []

    def answer(payload):
        seen.append(payload)
        if len(seen) <= bad_answers_first:
            return tool_answer(payload, {"extraction_confidence": 7})
        error = {"type": "error", "error": {"type": "authentication_error", "message": "x"}}
        return http.Response(401, json=error)

    use_api(answer)
    with pytest.raises(Exception) as caught:
        await claude_extractor.extract("INVOICE", "invoice")
    assert isinstance(caught.value.__cause__, anthropic.AuthenticationError)
