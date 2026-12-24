"""Failure handling with the real Instructor client on a fake transport."""

from __future__ import annotations

import asyncio
import json
import sys

import anthropic
import pytest

from app.services import claude_extractor, model_router
from app.services.model_router import ModelRouter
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


def tool_answer(payload, tool_input, stop_reason="tool_use"):
    name = payload["tools"][0]["name"]
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": payload["model"],
        "stop_reason": stop_reason,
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


ROWS = [
    {"description": "Bolt", "quantity": 1.0, "unit_price": 2.0},
    {"description": "Nut", "quantity": 3.0, "unit_price": 4.0},
]


async def correct(use_api, corrections, *, rows=ROWS, stop_reason="tool_use"):
    """Extract an invoice with *rows*, then answer the correction pass with *corrections*."""
    payloads = []

    def answer(payload):
        payloads.append(payload)
        if payload["tools"][0]["name"] == "apply_corrections":
            return tool_answer(payload, {"corrections": corrections}, stop_reason)
        first = {"invoice_number": "INV-1", "line_items": rows, "extraction_confidence": 0.1}
        return tool_answer(payload, first)

    use_api(answer)
    return await claude_extractor.extract("INVOICE", "invoice"), payloads


@pytest.mark.parametrize(
    "rows",
    [
        [],
        None,
        "Bolt, Nut",
        ROWS[:1],
        [*ROWS[:1], {"description": None}],  # a blank row is not a row
        [{"quantity": 1.0}, {"quantity": 5.0}],  # only the changed field was sent back
        [{**row, "unit_price": None, "price": 2.0} for row in ROWS[:1]] + [{"price": 4.0}],
    ],
)
async def test_corrected_list_that_lost_content_is_not_used(use_api, rows):
    result, _ = await correct(use_api, {"line_items": rows, "invoice_number": "INV-2"})
    kept = [(r["description"], r["quantity"], r["unit_price"]) for r in result.data["line_items"]]
    assert kept == [("Bolt", 1.0, 2.0), ("Nut", 3.0, 4.0)]
    assert result.data["invoice_number"] == "INV-2"  # the other corrections still apply
    assert result.corrections_applied is True
    assert "line_items" in result.review_notes[0]


@pytest.mark.parametrize(
    "rows",
    [
        [{**ROWS[0], "quantity": 9.0}, ROWS[1]],
        [*ROWS, {"description": "Washer"}],
        [{**ROWS[0], "unit_price": None}, ROWS[1]],  # an explicit null is an answer
    ],
)
async def test_corrected_list_with_every_row_replaces_the_first_one(use_api, rows):
    result, _ = await correct(use_api, {"line_items": rows})
    stored = [{k: v for k, v in r.items() if k in rows[0]} for r in result.data["line_items"]]
    assert stored == [dict.fromkeys(rows[0]) | row for row in rows]
    assert result.review_notes == []


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
@pytest.mark.parametrize("corrections", [{}, {"invoice_number": "INV"}, {"line_items": ROWS}])
async def test_correction_that_was_cut_off_is_not_used(use_api, corrections, stop_reason):
    result, _ = await correct(use_api, corrections, stop_reason=stop_reason)
    assert result.corrections_applied is False
    assert result.data["invoice_number"] == "INV-1"
    assert len(result.data["line_items"]) == 2
    assert "cut off" in result.review_notes[0]


async def test_correction_may_be_as_long_as_the_first_answer(use_api):
    _, payloads = await correct(use_api, {})
    assert payloads[1]["max_tokens"] >= payloads[0]["max_tokens"]


CASE = {
    "id": "case_1",
    "split": "golden",
    "doc_type": "invoice",
    "weight": 1.0,
    "input_text": "INVOICE",
    "expected": {"invoice_number": "INV-1", "notes": None},
    "critical_fields": ["invoice_number"],
}
# The first never validates; the second validates until a correction breaks it.
FAILING = {
    "never_validates": ({"extraction_confidence": 7}, {}),
    "broken_by_correction": (
        {"invoice_number": "INV-1", "extraction_confidence": 0.1},
        {"total_amount": "unknown"},
    ),
}


@pytest.fixture(params=FAILING)
def failing_api(request, use_api):
    first, corrections = FAILING[request.param]

    def answer(payload):
        if payload["tools"][0]["name"] == "apply_corrections":
            return tool_answer(payload, {"corrections": corrections})
        return tool_answer(payload, first)

    use_api(answer)


async def test_benchmark_counts_invalid_output_as_an_error(failing_api, monkeypatch, tmp_path):
    from scripts import benchmark

    fixture = tmp_path / "case_1.json"
    fixture.write_text("recorded earlier")
    monkeypatch.setattr(benchmark, "FIXTURE_DIR", tmp_path)
    row = await benchmark._run_case(CASE)
    assert row["error"]
    assert row["straight_through"] is False
    assert row["score"] == 0.0
    assert fixture.read_text() == "recorded earlier"


async def test_eval_run_72_counts_invalid_output_as_an_error(failing_api, monkeypatch, tmp_path):
    from scripts import eval_run_72

    fixture = tmp_path / "case_1.json"
    fixture.write_text("recorded earlier")
    dataset, out = tmp_path / "dataset.json", tmp_path / "run.json"
    dataset.write_text(json.dumps([CASE]))
    for name, path in (
        ("REPO", tmp_path),
        ("FIXTURE_DIR", tmp_path),
        ("DATASET", dataset),
        ("RUN_OUT", out),
    ):
        monkeypatch.setattr(eval_run_72, name, path)
    await eval_run_72.main()
    assert json.loads(out.read_text())["errors"] == ["case_1"]
    assert fixture.read_text() == "recorded earlier"


async def test_eval_predictions_record_invalid_output_as_an_error(failing_api):
    from scripts import eval_predictions

    predictions, _ = await eval_predictions.generate([CASE], eval_predictions._live_extract)
    assert predictions["case_1"]["error"]
    assert predictions["case_1"]["data"] == {}


async def test_repeated_correction_errors_move_the_next_first_pass_to_the_fallback(
    use_api, monkeypatch
):
    """Both passes share one breaker per model, as the README and ADR-0006 say."""
    first_pass_models = []
    both_first_passes_done = asyncio.Event()

    async def answer(payload):
        if payload["tools"][0]["name"] != "apply_corrections":
            first_pass_models.append(payload["model"])
            if len(first_pass_models) == 2:
                both_first_passes_done.set()
            return tool_answer(payload, {"extraction_confidence": 0.1})
        await both_first_passes_done.wait()  # a success in between would reset the count
        if payload["model"] == "main-model":
            error = {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}
            return http.Response(529, json=error)
        return tool_answer(payload, {"corrections": {}})

    use_api(answer)
    monkeypatch.setattr(
        claude_extractor.settings, "extraction_models", ["main-model", "fallback-model"]
    )
    router = ModelRouter(failure_threshold=2, recovery_timeout=60)
    monkeypatch.setattr(model_router, "get_shared_router", lambda _kind: router)
    await asyncio.gather(*(claude_extractor.extract("INVOICE", "invoice") for _ in range(2)))
    await claude_extractor.extract("INVOICE", "invoice")
    assert first_pass_models == ["main-model", "main-model", "fallback-model"]
