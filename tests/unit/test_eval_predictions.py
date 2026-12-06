"""Tests for scripts/eval_predictions.py and the graders that consume it. No model calls."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from scripts import eval_llm_judge
from scripts.eval_predictions import (
    PredictionError,
    agreement,
    attach_predictions,
    build_artifact,
    critical_fields,
    failing_cases,
    generate,
    load_predictions,
    mean_agreement,
    output_under_test,
    prompt_version,
)

GOLDEN = Path(__file__).resolve().parents[2] / "evals" / "golden_set.jsonl"


def _case(case_id: str = "inv_1") -> dict:
    return {
        "id": case_id,
        "doc_type": "invoice",
        "input_text": "Invoice INV-1 from Acme, total $100.00",
        "expected_output": {"invoice_number": "INV-1", "vendor_name": "Acme", "total_amount": 100.0},
        "tags": ["weight_1.0", "critical:invoice_number,total_amount"],
    }


def _write(tmp_path: Path, preds: dict, **overrides: object) -> Path:
    artifact = build_artifact(preds, model="m", revision="abc123", prompt_ver="builtin-defaults")
    artifact.update(overrides)
    path = tmp_path / "predictions.json"
    path.write_text(json.dumps(artifact))
    return path


def test_critical_fields_parsed_from_tag() -> None:
    assert critical_fields(_case()) == ["invoice_number", "total_amount"]
    assert critical_fields({"tags": ["weight_1.0"]}) == []


def test_correct_prediction_scores_high_and_wrong_prediction_scores_low() -> None:
    right = {**_case(), "prediction": dict(_case()["expected_output"])}
    wrong = {
        **_case(),
        "prediction": {"invoice_number": "INV-999", "vendor_name": "Other", "total_amount": 5.0},
    }
    assert agreement(right) == pytest.approx(1.0)
    assert agreement(wrong) < 0.5


def test_deliberately_wrong_predictions_pull_the_mean_below_a_floor() -> None:
    cases = [_case("a"), _case("b")]
    preds = {
        "a": {"data": dict(cases[0]["expected_output"]), "error": None},
        "b": {"data": {"invoice_number": "X", "vendor_name": "Y", "total_amount": 0.0}, "error": None},
    }
    mean, n = mean_agreement(attach_predictions(cases, preds))
    assert n == 2
    assert mean < 0.85  # the wrong prediction must be visible to the floor check


def test_output_under_test_never_falls_back_to_the_reference_answer() -> None:
    with pytest.raises(PredictionError, match="no prediction"):
        output_under_test(_case())


def test_judge_prompt_shows_the_prediction_not_the_reference() -> None:
    case = {**_case(), "prediction": {"invoice_number": "PREDICTED-ONLY-VALUE"}}
    case["expected_output"] = {"invoice_number": "REFERENCE-ONLY-VALUE"}
    prompt = eval_llm_judge._build_case_prompt(case)
    assert "PREDICTED-ONLY-VALUE" in prompt
    assert "REFERENCE-ONLY-VALUE" not in prompt


def test_judge_prompt_without_prediction_raises() -> None:
    with pytest.raises(PredictionError):
        eval_llm_judge._build_case_prompt(_case())


def test_load_predictions_requires_provenance_and_full_coverage(tmp_path: Path) -> None:
    cases = [_case("a"), _case("b")]
    ok = _write(tmp_path, {"a": {"data": {}, "error": None}, "b": {"data": {}, "error": None}})
    assert set(load_predictions(ok, cases)) == {"a", "b"}

    partial = _write(tmp_path, {"a": {"data": {}, "error": None}})
    with pytest.raises(PredictionError, match="no prediction"):
        load_predictions(partial, cases)

    no_rev = _write(tmp_path, {"a": {"data": {}, "error": None}}, source_revision="")
    with pytest.raises(PredictionError, match="source_revision"):
        load_predictions(no_rev, [_case("a")])

    with pytest.raises(PredictionError, match="not found"):
        load_predictions(tmp_path / "missing.json", cases)


def test_load_predictions_rejects_non_object_data(tmp_path: Path) -> None:
    path = _write(tmp_path, {"a": {"data": ["not", "an", "object"], "error": None}})
    with pytest.raises(PredictionError, match="data"):
        load_predictions(path, [_case("a")])


def test_generate_records_failures_instead_of_dropping_cases() -> None:
    async def fake_extract(text: str, doc_type: str) -> tuple[dict, str]:
        if "boom" in text:
            raise RuntimeError("provider down")
        return {"invoice_number": "INV-1"}, "claude-test"

    cases = [_case("ok"), {**_case("bad"), "input_text": "boom"}]
    preds, model = asyncio.run(generate(cases, fake_extract))
    assert preds["ok"] == {"data": {"invoice_number": "INV-1"}, "error": None}
    assert preds["bad"]["data"] == {}
    assert "RuntimeError" in preds["bad"]["error"]
    assert model == "claude-test"


def test_prompt_version_hashes_the_file_or_names_the_defaults(tmp_path: Path) -> None:
    assert prompt_version(tmp_path / "absent.yaml") == "builtin-defaults"
    f = tmp_path / "p.yaml"
    f.write_text("version: 1\n")
    first = prompt_version(f)
    f.write_text("version: 2\n")
    assert first != prompt_version(f)
    assert len(first) == 12


def test_golden_set_has_critical_tags_and_expected_output() -> None:
    lines = [json.loads(x) for x in GOLDEN.read_text().splitlines() if x.strip()]
    cases = [c for c in lines if "_meta" not in c]
    assert cases and all(isinstance(c["expected_output"], dict) for c in cases)
    assert any(critical_fields(c) for c in cases)


def test_load_predictions_rejects_mismatched_revision_or_prompt_version(tmp_path: Path) -> None:
    path = _write(tmp_path, {"a": {"data": {}, "error": None}})
    cases = [_case("a")]
    assert load_predictions(
        path, cases, expect_revision="abc123", expect_prompt_version="builtin-defaults"
    )
    with pytest.raises(PredictionError, match="revision"):
        load_predictions(path, cases, expect_revision="def456")
    with pytest.raises(PredictionError, match="prompt_version"):
        load_predictions(path, cases, expect_prompt_version="other")


def test_single_wrong_case_is_caught_even_when_the_mean_clears_the_floor() -> None:
    right = dict(_case("a")["expected_output"])
    cases = [_case(f"c{i}") for i in range(9)] + [_case("wrong")]
    preds = {c["id"]: {"data": dict(right), "error": None} for c in cases}
    preds["wrong"] = {"data": {}, "error": None}
    attached = attach_predictions(cases, preds)
    mean, _ = mean_agreement(attached)
    assert mean >= 0.85
    assert [cid for cid, _ in failing_cases(attached, 0.5)] == ["wrong"]
    assert failing_cases(attach_predictions(cases[:9], preds), 0.5) == []
