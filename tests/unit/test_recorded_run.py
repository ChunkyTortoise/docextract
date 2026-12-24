"""The recorded run must stop at its spend cap and keep every raw response. All offline."""

from __future__ import annotations

import json
import sys
from decimal import Decimal

import anthropic
import pytest

from app.services import claude_extractor
from app.services.llm_response import request_kwargs, tool_instruction
from scripts import recorded_run
from scripts.spend_guard import SpendGuard, price_usage, worst_case_usd

MODEL = "claude-sonnet-5-6"
# The HTTP library this SDK version was built on (httpx before 1.0, httpx2 since).
http = sys.modules[anthropic.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]]
CASES = json.loads(recorded_run.DATASET.read_text())


class FakeApi:
    """Answers each request in turn; the last answer repeats."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request):
        self.requests.append(json.loads(request.content))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        if callable(body):
            body = body(self.requests[-1])
        return http.Response(
            status, json=body, headers={"request-id": f"req_{len(self.requests):03d}"}
        )


def message(usage=None, model=MODEL, confidence=0.95):
    """A tool call that repeats the expected values of whichever case was sent."""

    def build(payload):
        text = json.dumps(payload["messages"], ensure_ascii=False)
        case = next(
            c for c in CASES if json.dumps(c["input_text"], ensure_ascii=False)[1:60] in text
        )
        body = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": payload["tools"][0]["name"],
                    "input": case["expected"] | {"extraction_confidence": confidence},
                }
            ],
            "usage": {"input_tokens": 1000, "output_tokens": 500} if usage is None else usage,
        }
        if usage == {}:
            del body["usage"]
        return body

    return build


ERROR = {"type": "error", "error": {"type": "api_error", "message": "x"}}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    async def no_wait(*_args, **_kwargs):
        return None

    monkeypatch.setattr(recorded_run.settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(recorded_run, "git_state", lambda: {"commit": "abc", "dirty": False})
    # The committed answer key does not pass this check yet; test_recorded_run_answer_key.py has it.
    monkeypatch.setattr(recorded_run, "answer_key_problems", lambda cases: [])
    monkeypatch.setattr("anthropic._base_client.anyio.sleep", no_wait)


async def run(tmp_path, api, *, limit=2, max_usd="5", name="run"):
    code = await recorded_run.run(
        output=tmp_path / name,
        ledger=tmp_path / "ledger.json",
        max_usd=Decimal(max_usd),
        limit=limit,
        transport=http.MockTransport(api),
    )
    return code, json.loads((tmp_path / name / "report.json").read_text())


def counted(tmp_path):
    return Decimal(json.loads((tmp_path / "ledger.json").read_text())["counted_usd"])


async def test_saves_raw_response_and_request_id(tmp_path):
    api = FakeApi((200, message()))
    code, report = await run(tmp_path, api)
    assert code == 0, report
    raw = json.loads((tmp_path / "run" / "raw" / "0001.json").read_text())
    assert raw["request_id"] == "req_001"
    assert raw["case_id"] == CASES[0]["id"]
    assert json.loads(raw["response_body"])["usage"]["output_tokens"] == 500
    assert report["per_case"][0]["request_ids"] == ["req_001"]
    assert report["measured_usd"] == pytest.approx(2 * 0.007)
    assert counted(tmp_path) == Decimal("0.014")
    assert "test-key" not in "".join(p.read_text() for p in tmp_path.rglob("*.json"))


async def test_cap_stops_before_the_call_that_could_pass_it(tmp_path):
    api = FakeApi((200, message({"input_tokens": 1000, "output_tokens": 15000})))
    code, report = await run(tmp_path, api, limit=10, max_usd="0.5")
    assert code == 3
    assert "cap" in report["stopped"]
    assert 0 < len(api.requests) < 10
    assert counted(tmp_path) <= Decimal("0.5")
    assert report["not_run"]
    assert report["case_count"] + len(report["not_run"]) == 10


async def test_cap_spans_the_smoke_run_and_the_full_run(tmp_path):
    api = FakeApi((200, message()))
    await run(tmp_path, api, limit=1, name="smoke")
    before = counted(tmp_path)
    await run(tmp_path, api, limit=1, name="full")
    assert counted(tmp_path) == 2 * before
    with pytest.raises(ValueError, match="ledger"):
        await run(tmp_path, api, limit=1, max_usd="4", name="other-cap")


@pytest.mark.parametrize(
    "answer",
    [
        (200, message({})),
        (200, message(model="claude-opus-5-6")),
        (200, message({"input_tokens": 1, "output_tokens": 1, "server_tool_use": {"n": 1}})),
    ],
    ids=["no-usage", "other-model", "server-tool"],
)
async def test_unpriced_response_stops_the_run(tmp_path, answer):
    api = FakeApi(answer)
    code, report = await run(tmp_path, api, limit=5)
    assert code == 3
    assert "unpriced" in report["stopped"]
    assert len(api.requests) == 1
    assert counted(tmp_path) > Decimal("0.1"), "keeps the worst case when usage is unreadable"


async def test_unlisted_model_is_refused_before_any_call(tmp_path, monkeypatch):
    monkeypatch.delitem(recorded_run.COST_PER_1K_TOKENS, MODEL)
    api = FakeApi((200, message()))
    code, report = await run(tmp_path, api)
    assert code == 3 and "unpriced" in report["stopped"]
    assert api.requests == []


async def test_failed_and_retried_calls_count_at_worst_case(tmp_path):
    api = FakeApi((529, ERROR), http.ReadTimeout("slow"), (200, message()))
    code, report = await run(tmp_path, api, limit=1)
    assert code == 0, report
    assert len(api.requests) == 3, "the SDK retries are visible to the guard"
    assert report["calls_without_usage"] == 2
    assert counted(tmp_path) > Decimal("0.32")
    assert report["measured_usd"] == pytest.approx(0.007)


async def test_rejected_request_stops_the_run(tmp_path):
    api = FakeApi((400, ERROR))
    code, report = await run(tmp_path, api, limit=5)
    assert code == 3 and "400" in report["stopped"]
    assert len(api.requests) == 1


async def test_correction_pass_is_metered_too(tmp_path):
    api = FakeApi((200, message(confidence=0.1)))
    _, report = await run(tmp_path, api, limit=1)
    assert len(api.requests) == 2
    assert report["per_case"][0]["calls"] == 2


async def test_only_the_named_model_and_no_forced_tool(tmp_path):
    api = FakeApi((200, message()))
    before = list(recorded_run.settings.extraction_models)
    await run(tmp_path, api, limit=1)
    sent = api.requests[0]
    assert sent["model"] == MODEL
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["tools"][0]["name"] in sent["system"][0]["text"]
    assert sent["max_tokens"] == 16000
    assert sent["output_config"] == {"effort": "medium"}
    assert recorded_run.settings.extraction_models == before
    assert claude_extractor.AsyncAnthropic is anthropic.AsyncAnthropic
    manifest = json.loads((tmp_path / "run" / "manifest.json").read_text())
    assert manifest["model"] == MODEL and manifest["max_usd"] == "5"
    assert len(manifest["dataset_sha256"]) == 64


async def test_refuses_a_dirty_tree_and_a_missing_key(tmp_path, monkeypatch):
    api = FakeApi((200, message()))
    monkeypatch.setattr(recorded_run, "git_state", lambda: {"commit": "abc", "dirty": True})
    with pytest.raises(ValueError, match="uncommitted"):
        await run(tmp_path, api)
    monkeypatch.setattr(recorded_run, "git_state", lambda: {"commit": "abc", "dirty": False})
    monkeypatch.setattr(recorded_run.settings, "anthropic_api_key", "")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        await run(tmp_path, api)
    assert not (tmp_path / "run").exists()
    assert api.requests == []


def test_command_line_refuses_more_than_the_approved_cap():
    with pytest.raises(SystemExit):
        recorded_run.parse_args(["--output-dir", "x", "--ledger", "y", "--max-usd", "5.01"])


def test_cache_tokens_are_priced():
    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "cache_creation_input_tokens": 2_000_000,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 1_000_000,
            "ephemeral_1h_input_tokens": 1_000_000,
        },
        "cache_read_input_tokens": 1_000_000,
    }
    assert price_usage(MODEL, usage) == Decimal("18.60")
    assert price_usage(MODEL, usage | {"inference_geo": "us"}) == Decimal("20.460")


def test_worst_case_covers_any_usage_the_request_allows():
    payload = {"model": MODEL, "max_tokens": 4096, "messages": []}
    size = 3000
    highest = {
        "input_tokens": 0,
        "output_tokens": 4096,
        "cache_creation_input_tokens": size,
        "cache_creation": {"ephemeral_1h_input_tokens": size},
        "inference_geo": "us",
    }
    assert worst_case_usd(payload, size) >= price_usage(MODEL, highest)


def test_default_models_keep_their_request():
    assert request_kwargs("claude-sonnet-4-6", max_tokens=4096) == {"max_tokens": 4096}
    assert tool_instruction("claude-sonnet-4-6", "Invoice") == ""


def test_guard_ledger_is_written_before_the_call(tmp_path):
    guard = SpendGuard(MODEL, Decimal("5"), tmp_path / "ledger.json", tmp_path)
    guard.reserve({"model": MODEL, "max_tokens": 1000}, 100)
    assert counted(tmp_path) > 0
