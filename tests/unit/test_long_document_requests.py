"""What the model is sent for a document longer than 8,000 characters."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import anthropic
import pytest
import yaml

from app.config import Settings
from app.services import claude_extractor, llm_tracer
from app.services.prompt_config import config as prompt_config
from tests.unit.test_extraction_failures_real_client import (  # noqa: F401
    http,
    tool_answer,
    use_api,
)
from worker.tasks import EXTRACTION_SHARE, SECONDS_TO_FINISH

TOTAL = "Total Due: 4321.00"
ROW = "Bolt, box of 100, see the attached delivery note for details\n"


def text_with_total_at(position: int) -> str:
    return (ROW * (position // len(ROW) + 1))[: position - 1] + "\n" + TOTAL + "\n"


async def requests_for(use_api, text: str, confidence: float = 0.95) -> list[dict]:  # noqa: F811
    seen: list[dict] = []

    def answer(payload):
        seen.append(payload)
        if payload["tools"][0]["name"] == "apply_corrections":
            return tool_answer(payload, {"corrections": {}})
        return tool_answer(payload, {"extraction_confidence": confidence})

    use_api(answer)
    await claude_extractor.extract(text, "invoice")
    return seen


async def test_a_total_at_character_20000_reaches_both_passes(use_api):  # noqa: F811
    first, second = await requests_for(use_api, text_with_total_at(20_000), confidence=0.1)
    assert TOTAL in json.dumps(first["messages"])
    assert TOTAL in json.dumps(second["messages"])


async def test_the_longest_held_out_invoice_is_read_whole(use_api):  # noqa: F811
    text = text_with_total_at(23_865)
    (request,) = await requests_for(use_api, text)
    assert TOTAL in json.dumps(request["messages"])
    assert claude_extractor._cut_notes(text) == []


async def test_text_past_the_limit_is_not_sent(use_api):  # noqa: F811
    """The limit caps what one document can cost."""
    limit = prompt_config.params.extract_text_limit
    (request,) = await requests_for(use_api, text_with_total_at(limit + 1))
    assert TOTAL not in json.dumps(request["messages"])


@pytest.mark.parametrize(("length", "said"), [(500, 8000), (8000, 8000), (8001, None)])
async def test_the_correction_prompt_states_how_much_text_it_holds(
    use_api,  # noqa: F811
    length,
    said,
):
    """Up to 8,000 characters the request is the recorded one, so its wording must not move."""
    said = said or prompt_config.params.extract_text_limit
    _, second = await requests_for(use_api, "x" * length, 0.1)
    assert f"(first {said} chars)" in json.dumps(second["messages"])


async def test_a_long_document_has_room_for_a_long_answer(use_api):  # noqa: F811
    short = await requests_for(use_api, "x" * 8000, 0.1)
    long = await requests_for(use_api, "x" * 8001, 0.1)
    assert [r["max_tokens"] for r in short] == [4096, 4096]
    assert [r["max_tokens"] for r in long] == [8192, 8192]


@pytest.mark.parametrize("rows", [None, [{"description": "Bolt"}]])
async def test_an_answer_cut_at_the_output_limit_goes_to_review(use_api, rows):  # noqa: F811
    """Rows after the cut are missing and nothing in the answer says so."""
    answer = {"extraction_confidence": 0.95, "invoice_number": "INV-1"}
    if rows:
        answer["line_items"] = rows
    calls = []

    def cut(payload):
        calls.append(payload)
        return tool_answer(payload, answer, stop_reason="max_tokens")

    use_api(cut)
    result = await claude_extractor.extract("short invoice", "invoice")
    assert result.schema_valid is False
    assert "cut off" in "; ".join(result.validation_errors)
    assert len(calls) == 1  # the same request would be cut again, and paid for again


def test_the_shipped_limit_covers_the_long_invoices():
    params = yaml.safe_load(Path("autoresearch/prompts.yaml").read_text())["params"]
    assert params["extract_text_limit"] >= 23_865


def test_two_long_answers_fit_in_the_time_limit_of_a_job():
    """A job stopped by its time limit stores nothing and is run, and paid for, again."""
    tokens_per_second = 75  # the held-out run of 2026-12-29 averaged 79 over both passes
    seconds = 2 * claude_extractor.LONG_ANSWER_TOKENS / tokens_per_second
    assert seconds < Settings.model_fields["job_timeout_seconds"].default - SECONDS_TO_FINISH


def test_two_long_answers_fit_in_the_time_for_extraction():
    """More than that ends at the deadline, and what was read by then goes to review."""
    tokens_per_second = 75
    seconds = 2 * claude_extractor.LONG_ANSWER_TOKENS / tokens_per_second
    assert seconds < Settings.model_fields["job_timeout_seconds"].default * EXTRACTION_SHARE


def slow_client(monkeypatch, answer):
    """Like use_api, but *answer* is awaited, so it can take time."""

    async def handle(request):
        payload = json.loads(request.content)
        return tool_answer(payload, await answer(payload))

    def client(**_kwargs):
        return anthropic.AsyncAnthropic(
            api_key="test-key",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(transport=http.MockTransport(handle)),
        )

    monkeypatch.setattr(claude_extractor, "AsyncAnthropic", client)


async def test_invalid_answers_stop_at_the_deadline(monkeypatch):
    """Each retry is another long answer. Past the job limit the job is run and paid for again."""
    calls = []

    async def invalid(payload):
        calls.append(payload)
        await asyncio.sleep(0.2)
        return {"extraction_confidence": 7}

    slow_client(monkeypatch, invalid)
    started = time.monotonic()
    result = await claude_extractor.extract("x" * 8001, "invoice", deadline=started + 0.3)
    assert time.monotonic() - started < 0.5
    assert len(calls) == 2
    assert result.schema_valid is False
    assert "did not finish in time" in "; ".join(result.validation_errors)
    assert llm_tracer._in_memory_traces[-1]["status"] == "error"


async def test_a_correction_past_the_deadline_keeps_the_first_answer(monkeypatch):
    async def answer(payload):
        if payload["tools"][0]["name"] == "apply_corrections":
            await asyncio.sleep(5)
            return {"corrections": {"invoice_number": "INV-2"}}
        return {"extraction_confidence": 0.1, "invoice_number": "INV-1"}

    slow_client(monkeypatch, answer)
    started = time.monotonic()
    result = await claude_extractor.extract("INVOICE", "invoice", deadline=started + 0.3)
    assert time.monotonic() - started < 1
    assert result.data["invoice_number"] == "INV-1"
    assert "did not finish in time" in "; ".join(result.review_notes)


async def test_without_a_deadline_a_slow_answer_is_waited_for(monkeypatch):
    async def answer(_payload):
        await asyncio.sleep(0.2)
        return {"extraction_confidence": 0.95, "invoice_number": "INV-1"}

    slow_client(monkeypatch, answer)
    result = await claude_extractor.extract("INVOICE", "invoice")
    assert result.data["invoice_number"] == "INV-1"
