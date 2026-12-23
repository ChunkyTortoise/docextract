"""Tests for scripts/eval_decision_models.py. No network: every call uses a mock transport."""
from __future__ import annotations

import json

import httpx
import pytest

from app.services.classifier import DOCUMENT_TYPES
from app.services.prompt_config import config as prompt_config
from scripts import eval_decision_models as edm

KEYS = {"GEMINI_API_KEY": "g-test", "SUBQ_API_KEY": "s-test", "ANTHROPIC_API_KEY": "a-test"}


def _probs(top: str, p: float) -> dict[str, float]:
    rest = (1 - p) / (len(DOCUMENT_TYPES) - 1)
    return {t: (p if t == top else rest) for t in DOCUMENT_TYPES}


def _gemini_body(top: str = "invoice", p: float = 0.9) -> dict:
    return {
        "answers": {
            edm.QUESTION_KEY: {
                "type": "choice", "choice": top, "probabilities": _probs(top, p), "confidence": p,
            }
        },
        "usage": {"total_input_tokens": 300, "total_output_tokens": 0},
    }


def _row(label: str, predicted: str | None, confidence: float = 0.9, **kw) -> dict:
    row = {
        "id": "x", "slice": "golden", "label": label, "predicted": predicted,
        "confidence": confidence, "latency_ms": 100.0, "input_tokens": 100,
        "output_tokens": 0, "error": None,
    }
    row.update(kw)
    return row


# --- corpus -----------------------------------------------------------------


def test_corpus_has_all_three_slices_and_out_of_scope_is_unknown():
    cases = edm.load_cases()
    by_slice: dict[str, list] = {}
    for case in cases:
        by_slice.setdefault(case["slice"], []).append(case)
    assert set(by_slice) == {"golden", "adversarial", "out_of_scope"}
    assert len(by_slice["out_of_scope"]) >= 20
    assert {c["label"] for c in by_slice["out_of_scope"]} == {"unknown"}
    assert len({c["id"] for c in cases}) == len(cases)
    assert {c["label"] for c in cases} <= set(DOCUMENT_TYPES)


def test_blank_documents_are_relabeled_unknown():
    labels = {c["id"]: c["label"] for c in edm.load_cases()}
    assert edm.LABEL_OVERRIDES
    for case_id in edm.LABEL_OVERRIDES:
        assert labels[case_id] == "unknown"


def test_retired_cases_are_skipped(tmp_path):
    path = tmp_path / "set.jsonl"
    path.write_text(
        '{"_meta": {}}\n'
        '{"id": "a", "doc_type": "invoice", "input_text": "x"}\n'
        '{"id": "b", "doc_type": "invoice", "input_text": "y", "retired": true}\n'
    )
    assert [c["id"] for c in edm.load_cases({"golden": path})] == ["a"]


def test_option_descriptions_match_the_production_prompt():
    assert list(edm.OPTIONS) == DOCUMENT_TYPES
    for name, description in edm.OPTIONS.items():
        assert f"- {name}: {description}" in prompt_config.classify_prompt


# --- requests ---------------------------------------------------------------


def test_every_provider_sees_the_same_truncated_text():
    limit = prompt_config.params.classify_text_limit
    text = "A" * limit + "TAIL"
    for provider in edm.PROVIDERS.values():
        body = json.dumps(provider.build_body(text))
        assert "A" * limit in body
        assert "TAIL" not in body


def test_gemini_request_shape():
    body = edm.PROVIDERS["gemini"].build_body("hello")
    question = body["questions"][edm.QUESTION_KEY]
    assert body["model"] == "gemini-decision-2"
    assert "hello" in body["input"]
    assert question["type"] == "choice"
    assert question["criteria"] == edm.OPTIONS


def test_subq_request_opts_out_of_storage():
    body = edm.PROVIDERS["subq"].build_body("hello")
    assert body["model"] == "subq-snap-1.3"
    assert body["store"] is False
    assert "hello" in body["state"]


def test_claude_request_forces_the_production_tool():
    body = edm.PROVIDERS["claude"].build_body("hello")
    assert body["tool_choice"] == {"type": "tool", "name": "classify_document"}
    assert body["messages"][0]["content"] == prompt_config.classify_prompt.format(text="hello")


# --- calls ------------------------------------------------------------------


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _case(**kw) -> dict:
    return {"id": "c1", "slice": "golden", "label": "invoice", "input_text": "INVOICE", **kw}


@pytest.mark.parametrize(
    ("name", "url_part", "header", "body", "tokens"),
    [
        ("gemini", "generativelanguage.googleapis.com/v1beta/decisions", "x-goog-api-key",
         _gemini_body(), (300, 0)),
        ("subq", "api.subq.ai/v1/systemone", "authorization",
         {"answers": _gemini_body()["answers"], "usage": {"input_tokens": 280, "output_tokens": 0}},
         (280, 0)),
        ("claude", "api.anthropic.com/v1/messages", "x-api-key",
         {"content": [{"type": "tool_use", "name": "classify_document",
                       "input": {"document_type": "invoice", "confidence": 0.9, "reasoning": "r"}}],
          "usage": {"input_tokens": 700, "output_tokens": 60}},
         (700, 60)),
    ],
)
def test_call_parses_each_provider(name, url_part, header, body, tokens):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"] = str(request.url), request.headers
        return httpx.Response(200, json=body)

    row = edm.call_case(_client(handler), edm.PROVIDERS[name], _case(), KEYS)
    assert url_part in seen["url"]
    assert "test" in seen["headers"][header]
    assert row["predicted"] == "invoice"
    assert row["confidence"] == pytest.approx(0.9)
    assert (row["input_tokens"], row["output_tokens"]) == tokens
    assert row["error"] is None
    assert row["latency_ms"] >= 0


def test_http_error_is_an_error_not_an_unknown_and_hides_the_key():
    row = edm.call_case(
        _client(lambda r: httpx.Response(401, text="bad key g-test")),
        edm.PROVIDERS["gemini"], _case(), KEYS,
    )
    assert row["predicted"] is None
    assert "401" in row["error"]
    assert "g-test" not in row["error"]


@pytest.mark.parametrize("payload", [{}, {"answers": {}}, _gemini_body("spaceship")])
def test_unusable_reply_is_an_error(payload):
    row = edm.call_case(
        _client(lambda r: httpx.Response(200, json=payload)),
        edm.PROVIDERS["gemini"], _case(), KEYS,
    )
    assert row["predicted"] is None
    assert row["error"]


def test_rate_limit_is_retried_using_retry_after():
    replies = [
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(200, json=_gemini_body()),
    ]
    waits: list[float] = []
    row = edm.call_case(
        _client(lambda r: replies.pop(0)), edm.PROVIDERS["gemini"], _case(), KEYS,
        sleep=waits.append,
    )
    assert waits == [2.0]
    assert row["predicted"] == "invoice"
    assert row["attempts"] == 2


def test_timeout_is_recorded_after_retries():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    row = edm.call_case(
        _client(handler), edm.PROVIDERS["gemini"], _case(), KEYS, sleep=lambda s: None
    )
    assert row["predicted"] is None
    assert "ReadTimeout" in row["error"]
    assert row["attempts"] == edm.MAX_ATTEMPTS


# --- metrics ----------------------------------------------------------------


def test_errors_stay_in_the_accuracy_denominator():
    out = edm.summarize([_row("invoice", "invoice"), _row("invoice", None, error="HTTP 500")], "gemini")
    assert out["accuracy"] == 0.5
    assert out["errors"] == 1


def test_error_on_out_of_scope_case_is_not_a_correct_rejection():
    out = edm.summarize([_row("unknown", None, slice="out_of_scope", error="HTTP 500")], "gemini")
    assert out["accuracy"] == 0.0
    assert out["at_threshold"]["false_accept_rate"] is None


def test_threshold_turns_low_confidence_into_unknown():
    rows = [
        _row("unknown", "invoice", 0.4), _row("unknown", "invoice", 0.8),
        _row("invoice", "invoice", 0.5), _row("invoice", "invoice", 0.9),
    ]
    at = edm.score_at_threshold(rows, 0.6)
    assert at["false_accept_rate"] == 0.5
    assert at["false_reject_rate"] == 0.5
    assert at["accuracy"] == 0.5


def test_calibration_scores():
    perfect = [_row("invoice", "invoice", 1.0), _row("invoice", "receipt", 0.0)]
    assert edm.brier(perfect) == 0.0
    assert edm.expected_calibration_error(perfect) == 0.0
    overconfident = [_row("invoice", "receipt", 1.0)]
    assert edm.brier(overconfident) == 1.0
    assert edm.expected_calibration_error(overconfident) == 1.0


def test_cost_uses_measured_tokens_and_list_price():
    rows = [_row("invoice", "invoice", input_tokens=1_000_000, output_tokens=1_000_000)]
    provider = edm.PROVIDERS["claude"]
    out = edm.summarize(rows, "claude")
    assert out["cost_usd"] == pytest.approx(provider.usd_per_m_input + provider.usd_per_m_output)


def test_summary_of_nothing_has_no_invented_numbers():
    out = edm.summarize([], "gemini")
    assert out["accuracy"] is None
    assert out["latency_ms"] == {"p50": None, "p95": None}


# --- CLI safety -------------------------------------------------------------


@pytest.fixture
def no_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network client created")

    monkeypatch.setattr(edm.httpx, "Client", boom)


def test_default_run_is_dry(no_network, tmp_path, capsys):
    out = tmp_path / "r.json"
    assert edm.main(["--out", str(out)]) == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert not out.exists()


def test_live_needs_synthetic_confirmation(no_network, tmp_path):
    assert edm.main(["--live", "--out", str(tmp_path / "r.json")]) == 2


def test_live_out_of_scope_only_needs_no_confirmation_but_needs_a_key(no_network, monkeypatch, tmp_path):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    args = ["--live", "--slices", "out_of_scope", "--out", str(tmp_path / "r.json")]
    assert edm.main(args) == 2


def test_live_run_writes_report_and_names_skipped_providers(monkeypatch, tmp_path):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    real = httpx.Client
    monkeypatch.setattr(
        edm.httpx, "Client",
        lambda **kw: real(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json=_gemini_body("unknown", 0.95)))),
    )
    out = tmp_path / "r.json"
    args = ["--live", "--slices", "out_of_scope", "--limit", "3", "--out", str(out)]
    assert edm.main(args) == 0
    report = json.loads(out.read_text())
    assert report["skipped"] == ["claude", "subq"]
    assert report["providers"]["gemini"]["accuracy"] == 1.0
    assert len(report["rows"]["gemini"]) == 3
    assert "g-test" not in out.read_text()
    assert "input_text" not in out.read_text()


# --- failures during a paid run ----------------------------------------------


def test_null_token_count_is_an_error_row_that_can_be_summarized():
    body = _gemini_body()
    body["usage"]["total_input_tokens"] = None
    row = edm.call_case(
        _client(lambda r: httpx.Response(200, json=body)), edm.PROVIDERS["gemini"], _case(), KEYS
    )
    assert "unusable reply" in row["error"]
    assert edm.summarize([row], "gemini")["errors"] == 1


@pytest.mark.parametrize("header", ["-1", "nan", "inf", "soon"])
def test_bad_retry_after_falls_back_to_a_usable_delay(header):
    delay = edm._retry_delay(httpx.Response(429, headers={"retry-after": header}), 1)
    assert 0 <= delay <= 60


@pytest.mark.parametrize("stop", [KeyboardInterrupt, RuntimeError])
def test_stopped_run_keeps_finished_rows(monkeypatch, tmp_path, stop):
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    done = {"id": "a", "slice": "out_of_scope", "label": "unknown", "predicted": "unknown",
            "confidence": 0.9, "latency_ms": 1.0, "input_tokens": 1, "output_tokens": 0,
            "attempts": 1, "error": None}
    replies = [done, stop("stopped")]

    def fake_call(*args, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(edm, "call_case", fake_call)
    out = tmp_path / "r.json"
    out.write_text("earlier full report")
    args = ["--live", "--slices", "out_of_scope", "--providers", "gemini", "--out", str(out)]
    if stop is KeyboardInterrupt:
        assert edm.main(args) == 130
    else:
        with pytest.raises(stop):
            edm.main(args)
    assert out.read_text() == "earlier full report"
    report = json.loads((tmp_path / "r.partial.json").read_text())
    assert report["complete"] is False
    assert len(report["rows"]["gemini"]) == 1
