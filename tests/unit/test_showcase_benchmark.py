"""Exercise the live report path offline with deterministic provider results."""

import json
from types import SimpleNamespace

import pytest

from app.services import claude_extractor, llm_tracer
from scripts import benchmark


def test_wrapped_usage_and_incomplete_pricing():
    ctx = llm_tracer.TraceContext("claude-sonnet-4-6", "extract", None, None)
    usage = SimpleNamespace(input_tokens=1000, output_tokens=100)
    ctx.record_response(SimpleNamespace(_raw_response=SimpleNamespace(usage=usage)))
    trace = ctx.to_dict()
    assert benchmark.price_traces([trace, trace])["estimated_cost_usd"] == pytest.approx(0.009)
    assert benchmark.price_traces([])["estimated_cost_usd"] is None
    for override in (
        {"input_tokens": None},
        {"model": "unknown"},
        {"cache_read_tokens": 1},
        {"cache_creation_tokens": 1},
        {"status": "error"},
        {"retries": 1},
    ):
        result = benchmark.price_traces([trace, trace | override])
        assert result["estimated_cost_usd"] is None
        assert result["priced_calls"] == 1


@pytest.mark.asyncio
async def test_isolated_report_and_failure_accounting(tmp_path, monkeypatch):
    cases = json.loads(benchmark.DATASET.read_text())[:2]

    async def fake_extract(text, doc_type):
        if text != cases[0]["input_text"]:
            raise RuntimeError("private provider message")
        return claude_extractor.ExtractionResult(data=cases[0]["expected"], confidence=1)

    monkeypatch.setattr(benchmark, "_load_env", lambda: None)
    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    output = tmp_path / "run"
    with pytest.raises(SystemExit) as failure:
        await benchmark.main(2, output)
    assert failure.value.code == 1
    report = json.loads((output / "report.json").read_text())
    assert report["errors"] == [cases[1]["id"]]
    assert report["per_case"][1]["error"] == "RuntimeError"
    assert report["field_acc_combined"] == 1
    assert report["field_acc_all_attempts"] == round(
        cases[0]["weight"] / sum(case["weight"] for case in cases), 4
    )
    assert report["estimated_avg_cost_per_doc_usd"] is None
    assert len(list((output / "predictions").glob("*.json"))) == 1
    with pytest.raises(FileExistsError):
        await benchmark.main(2, output)


def test_latency_and_estimate_denominators():
    row = dict(
        id="a",
        split="golden",
        doc_type="invoice",
        error=None,
        score=1,
        weight=1,
        straight_through=True,
        estimated_cost_usd=0.04,
    )
    rows = [row | {"latency_ms": ms} for ms in (400, 100, 200)]
    report = benchmark.summarize(rows)
    assert report["latency_ms_p50"] == 200
    assert report["latency_ms_p95"] == 400
    assert report["estimated_avg_cost_per_doc_usd"] == 0.04
    rows[0]["estimated_cost_usd"] = None
    assert benchmark.summarize(rows)["estimated_avg_cost_per_doc_usd"] is None
    failed = benchmark.summarize([rows[0] | {"error": "TimeoutError", "score": 0}])
    assert failed["field_acc_combined"] is None
    assert failed["latency_ms_p95"] is None
    assert failed["field_acc_all_attempts"] == 0
