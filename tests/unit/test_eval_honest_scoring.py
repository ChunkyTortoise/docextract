"""The eval must be able to report a bad result: real confidence, and money to the cent."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import claude_extractor
from app.services.claude_extractor import ExtractionResult
from autoresearch import fixtures
from autoresearch.eval import (
    CaseResult,
    brier_score,
    calibration_curve,
    critical_exact,
    model_comparison_table,
    run_eval,
    score_extraction,
    score_fields,
)
from scripts import rescore_recorded
from scripts.run_eval_ci import build_markdown_summary

# Five equal fields, one of them right: accuracy 0.20.
CASE = {
    "id": "one_right_of_five",
    "doc_type": "invoice",
    "input_text": "INVOICE",
    "expected": {
        "subtotal": 10.0,
        "tax_amount": 20.0,
        "discount_amount": 30.0,
        "total_amount": 40.0,
        "currency": "USD",
    },
    "critical_fields": [],
}
ONE_RIGHT = {
    "subtotal": 1.0,
    "tax_amount": 2.0,
    "discount_amount": 3.0,
    "total_amount": 4.0,
    "currency": "USD",
}


async def _replay(monkeypatch: pytest.MonkeyPatch, **recording) -> list[CaseResult]:
    recorded = {"model": "m", "parsed_extraction": ONE_RIGHT, **recording}
    monkeypatch.setattr(fixtures, "load_golden_response", lambda _case_id: recorded)
    _, results = await run_eval([CASE], golden=True)
    return results


async def test_confident_and_wrong_shows_the_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    results = await _replay(monkeypatch, confidence=0.99)

    assert results[0].score == pytest.approx(0.20)
    assert results[0].confidence == 0.99
    assert brier_score(results) == pytest.approx(0.79**2)
    [top_bin] = calibration_curve(results)
    assert (top_bin["avg_confidence"], top_bin["avg_accuracy"]) == (0.99, 0.2)
    report = build_markdown_summary(0.2, results, None, True)
    assert "| **Brier Score** | 0.6241 (1 of 1 cases report a confidence) |" in report


@pytest.mark.parametrize("bad", [None, "0.9", True, -0.1, 1.5, float("nan")])
async def test_a_recording_without_a_usable_confidence_is_not_available(
    monkeypatch: pytest.MonkeyPatch, bad: object
) -> None:
    results = await _replay(monkeypatch, confidence=bad)

    assert results[0].confidence is None
    assert brier_score(results) is None
    assert calibration_curve(results) == []
    assert model_comparison_table(results)[0]["avg_confidence"] is None
    assert "| **Brier Score** | not available |" in build_markdown_summary(0.2, results, None, True)


async def test_an_old_recording_with_no_confidence_key_is_not_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results = await _replay(monkeypatch)

    assert results[0].confidence is None
    assert "not available" in build_markdown_summary(0.2, results, None, True)


def test_a_reported_confidence_of_zero_counts() -> None:
    """0.0 is an answer the model gives, for example on a blank page. It is not "missing"."""
    sure_it_failed = CaseResult("a", "invoice", 1.0, 1.0, 1.0, 0, True, confidence=0.0)

    assert brier_score([sure_it_failed]) == 1.0
    assert calibration_curve([sure_it_failed])[0]["count"] == 1


@pytest.mark.parametrize(
    ("extracted", "credit"),
    [
        (1080.0, 1.0),
        ("1080.00", 1.0),
        (1080.0000001, 1.0),
        (1080.01, 0.0),
        (1079.5, 0.0),
        (1090.8, 0.0),
        (-1080.0, 0.0),
        ("1080.00 USD", 0.0),
        (float("nan"), 0.0),
        (float("inf"), 0.0),
        (10**400, 0.0),
        ([1080.0], 0.0),
    ],
)
def test_money_matches_to_the_cent_or_earns_nothing(extracted: object, credit: float) -> None:
    assert score_extraction({"total_amount": extracted}, {"total_amount": 1080.0}, []) == credit


def test_money_inside_a_row_matches_to_the_cent() -> None:
    expected = {"line_items": [{"description": "Widget", "total": 1000.0}]}
    off_by_five = {"line_items": [{"description": "Widget", "total": 1005.0}]}

    assert score_extraction(off_by_five, expected, []) == 0.5


def test_exact_critical_count_gives_no_partial_credit() -> None:
    expected = {"invoice_number": "INV-2024-007", "total_amount": 1080.0, "notes": "Net 30"}
    extracted = {"invoice_number": "INV-2O24-OO7", "total_amount": 1080.0, "notes": "x"}
    fields = score_fields(extracted, expected, ["invoice_number", "total_amount"])

    assert next(f for f in fields if f.name == "invoice_number").score > 0.7
    assert critical_exact(fields) == (1, 2)


async def test_report_shows_exact_critical_fields_apart_from_the_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(CASE, "critical_fields", ["currency", "total_amount"])
    results = await _replay(monkeypatch)

    assert (results[0].critical_exact, results[0].critical_total) == (1, 2)
    report = build_markdown_summary(results[0].score, results, None, True)
    assert "| **Critical Fields Exact** | 1/2 |" in report


@pytest.mark.parametrize("run", ["recorded-sonnet-5-6", "recorded-sonnet-5-6-iso-dates"])
def test_published_rescore_matches_the_scorer(run: str) -> None:
    folder = rescore_recorded.REPO / "docs" / "evidence" / run / "full"
    current = rescore_recorded.rescore(folder)

    assert json.loads((folder / "rescored.json").read_text()) == current
    readme = (folder.parent / "README.md").read_text()
    assert f"{current['field_score_all_attempts']:.4f}" in readme
    assert f"{current['critical_fields_exact']} of {current['critical_fields']}" in readme
    assert f"{current['brier_score']:.4f}" in readme


@pytest.mark.parametrize("body", [None, "not json", '{"content": null}', '{"content": [{}]}'])
def test_a_raw_response_without_an_answer_has_no_confidence(tmp_path: Path, body: object) -> None:
    (tmp_path / "raw.json").write_text(json.dumps({"response_body": body}))

    assert rescore_recorded.confidence_from_raw(tmp_path, ["raw.json"]) is None


async def test_a_failed_live_extraction_has_no_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """The extractor fills in 0.0 when no answer came back. The model did not report that."""

    async def failed(*_args: object) -> ExtractionResult:
        return ExtractionResult(data={}, confidence=0.0, schema_valid=False)

    monkeypatch.setattr(claude_extractor, "extract", failed)
    _, [result] = await run_eval([CASE])

    assert result.confidence is None


@pytest.mark.parametrize(
    ("extracted", "expected", "score"),
    [
        (0.006, 0.002, 0.0),  # a unit price three times too high
        (0.004, 0, 0.0),
        ("0.006", 0.002, 0.0),
        (1_000_000_000.01, 1_000_000_000.00, 0.0),
        (21.99, 22.00, 0.0),
        (0.1 + 0.2, 0.3, 1.0),
        (sum([0.1] * 100_000), 10_000.0, 1.0),
        ("22.00", 22.0, 1.0),
        (22, 22.0, 1.0),
        (float("inf"), float("inf"), 0.0),
        (float("nan"), 0, 0.0),
    ],
)
def test_a_number_matches_only_when_it_is_the_same_number(extracted, expected, score) -> None:
    assert score_extraction({"rate": extracted}, {"rate": expected}, []) == score
