"""Unit tests for scripts/eval_gate.py — pure-python logic, no API calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.eval_gate import (
    ABSOLUTE_FLOORS,
    RELATIVE_DROP_TOLERANCE,
    REQUIRED_METRICS,
    build_html_report,
    build_pr_comment,
    check_thresholds,
    extract_baseline_metrics,
    extract_flat_floored_metrics,
    extract_judge_metrics,
    extract_promptfoo_metrics,
    extract_ragas_metrics,
    extract_replay_metrics,
    is_improved,
    load_json,
)

# ---------------------------------------------------------------------------
# load_json
# ---------------------------------------------------------------------------


def test_load_json_reads_valid_file(tmp_path: Path) -> None:
    data = {"score": 0.9, "count": 28}
    p = tmp_path / "data.json"
    p.write_text(json.dumps(data))
    assert load_json(p) == data


def test_load_json_returns_none_for_missing_file(tmp_path: Path) -> None:
    assert load_json(tmp_path / "nonexistent.json") is None


def test_load_json_returns_none_for_invalid_json(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("not valid json {{")
    assert load_json(p) is None


# ---------------------------------------------------------------------------
# extract_promptfoo_metrics
# ---------------------------------------------------------------------------


def test_extract_promptfoo_metrics_valid() -> None:
    data = {"results": {"stats": {"successes": 45, "failures": 5}}}
    result = extract_promptfoo_metrics(data)
    assert result["promptfoo_pass_rate"] == pytest.approx(0.9, abs=1e-4)
    assert result["promptfoo_total"] == 50
    assert result["promptfoo_failures"] == 5


def test_extract_promptfoo_metrics_none_input() -> None:
    assert extract_promptfoo_metrics(None) == {}


def test_extract_promptfoo_metrics_zero_total() -> None:
    data = {"results": {"stats": {"successes": 0, "failures": 0}}}
    assert extract_promptfoo_metrics(data) == {}


# ---------------------------------------------------------------------------
# extract_ragas_metrics
# ---------------------------------------------------------------------------


def test_extract_ragas_metrics_valid() -> None:
    data = {"metrics": {"faithfulness": 0.91, "answer_relevancy": 0.85, "context_precision": 0.78}}
    result = extract_ragas_metrics(data)
    assert result["faithfulness"] == 0.91
    assert result["answer_relevancy"] == 0.85
    assert result["context_precision"] == 0.78


def test_extract_ragas_metrics_none_input() -> None:
    assert extract_ragas_metrics(None) == {}


# ---------------------------------------------------------------------------
# extract_judge_metrics
# ---------------------------------------------------------------------------


def test_extract_judge_metrics_valid() -> None:
    data = {"pass_rate": 0.88, "avg_scores": {"faithfulness": 0.93}, "case_count": 51}
    result = extract_judge_metrics(data)
    assert result["judge_pass_rate"] == 0.88
    assert result["judge_avg_faithfulness"] == 0.93
    assert result["judge_case_count"] == 51


def test_extract_judge_metrics_none_input() -> None:
    assert extract_judge_metrics(None) == {}


# ---------------------------------------------------------------------------
# extract_baseline_metrics
# ---------------------------------------------------------------------------


def test_extract_baseline_metrics_valid() -> None:
    data = {"overall_score": 0.9555, "case_count": 28}
    result = extract_baseline_metrics(data)
    assert result["extraction_f1"] == pytest.approx(0.9555)


def test_extract_baseline_metrics_none_input() -> None:
    assert extract_baseline_metrics(None) == {}


# ---------------------------------------------------------------------------
# check_thresholds
# ---------------------------------------------------------------------------


def test_check_thresholds_all_pass() -> None:
    combined = {
        "faithfulness": 0.91,
        "answer_relevancy": 0.85,
        "context_precision": 0.80,
        "extraction_f1": 0.93,
        "judge_pass_rate": 0.85,
    }
    baseline = {k: v - 0.01 for k, v in combined.items()}  # all improved
    failures = check_thresholds(combined, baseline)
    assert failures == []


def test_check_thresholds_absolute_floor_fail() -> None:
    floor = ABSOLUTE_FLOORS["faithfulness"]
    combined = {"faithfulness": floor - 0.05}  # clearly below floor
    failures = check_thresholds(combined, {})
    assert any(f["metric"] == "faithfulness" for f in failures)


def test_check_thresholds_relative_drop_fail() -> None:
    # Drop > RELATIVE_DROP_TOLERANCE
    baseline = {"faithfulness": 0.90}
    drop_pct = RELATIVE_DROP_TOLERANCE + 0.01
    combined = {"faithfulness": 0.90 * (1 - drop_pct)}
    failures = check_thresholds(combined, baseline)
    assert any(f["metric"] == "faithfulness" for f in failures)


def test_check_thresholds_drop_within_tolerance() -> None:
    baseline = {"faithfulness": 0.90}
    drop_pct = RELATIVE_DROP_TOLERANCE - 0.01
    combined = {"faithfulness": 0.90 * (1 - drop_pct)}
    failures = check_thresholds(combined, baseline)
    # No relative-drop failure; value is still above absolute floor
    assert all(f["metric"] != "faithfulness" for f in failures)


def test_check_thresholds_without_required_ignores_absent_metrics() -> None:
    # Library default: only metrics present are checked. The CLI always passes REQUIRED_METRICS.
    failures = check_thresholds({"promptfoo_total": 50}, {})
    assert failures == []


def _full_run() -> dict:
    return {
        "faithfulness": 0.91,
        "answer_relevancy": 0.86,
        "context_precision": 0.81,
        "extraction_f1": 0.95,
        "judge_pass_rate": 0.9,
        "promptfoo_pass_rate": 0.95,
    }


def test_required_metrics_cover_every_absolute_floor() -> None:
    assert set(REQUIRED_METRICS) == set(ABSOLUTE_FLOORS)
    assert "promptfoo_pass_rate" in ABSOLUTE_FLOORS


def test_required_metrics_complete_run_passes() -> None:
    assert check_thresholds(_full_run(), {}, required=REQUIRED_METRICS) == []


@pytest.mark.parametrize("missing", sorted(ABSOLUTE_FLOORS))
def test_required_metric_missing_fails_closed(missing: str) -> None:
    combined = _full_run()
    del combined[missing]
    failures = check_thresholds(combined, {}, required=REQUIRED_METRICS)
    assert [f["metric"] for f in failures] == [missing]
    assert "missing" in failures[0]["reason"]


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "0.9", True])
def test_required_metric_non_finite_or_wrong_type_fails_closed(bad: object) -> None:
    combined = _full_run()
    combined["faithfulness"] = bad
    failures = check_thresholds(combined, {}, required=REQUIRED_METRICS)
    assert any(f["metric"] == "faithfulness" for f in failures)


def test_promptfoo_pass_rate_has_a_floor() -> None:
    combined = _full_run()
    combined["promptfoo_pass_rate"] = ABSOLUTE_FLOORS["promptfoo_pass_rate"] - 0.1
    failures = check_thresholds(combined, {}, required=REQUIRED_METRICS)
    assert [f["metric"] for f in failures] == ["promptfoo_pass_rate"]


def test_hundred_failed_promptfoo_cases_fail_the_gate() -> None:
    data = {"results": {"stats": {"successes": 0, "failures": 100}}}
    combined = {**_full_run(), **extract_promptfoo_metrics(data)}
    failures = check_thresholds(combined, {}, required=REQUIRED_METRICS)
    assert any(f["metric"] == "promptfoo_pass_rate" for f in failures)


def test_extract_ragas_metrics_absent_values_stay_absent() -> None:
    # An empty or partial Ragas artifact must not become 0.0 scores or a pass.
    assert extract_ragas_metrics({"metrics": {}}) == {}
    assert extract_ragas_metrics({"metrics": {"faithfulness": 0.9}}) == {"faithfulness": 0.9}


def test_extract_judge_metrics_absent_values_stay_absent() -> None:
    assert extract_judge_metrics({}) == {}


def test_replay_metrics_supply_the_current_extraction_score() -> None:
    assert extract_replay_metrics({"field_acc_combined": 0.9555}) == {"extraction_f1": 0.9555}
    assert extract_replay_metrics(None) == {}
    assert extract_replay_metrics({"field_acc_combined": float("nan")}) == {}


def test_stored_baseline_is_not_a_current_score() -> None:
    # Only the replay artifact can supply extraction_f1 for the current run.
    combined = {k: v for k, v in _full_run().items() if k != "extraction_f1"}
    failures = check_thresholds(combined, {"extraction_f1": 0.95}, required=REQUIRED_METRICS)
    assert [f["metric"] for f in failures] == ["extraction_f1"]


# ---------------------------------------------------------------------------
# build_pr_comment
# ---------------------------------------------------------------------------


def test_build_pr_comment_pass() -> None:
    combined = {"faithfulness": 0.91, "answer_relevancy": 0.85}
    baseline = {"faithfulness": 0.89, "answer_relevancy": 0.83}
    comment = build_pr_comment(combined, baseline, failures=[], mode="pull_request")
    assert "PASS" in comment
    assert "Faithfulness" in comment  # build_pr_comment title-cases metric names


def test_build_pr_comment_fail_includes_failures() -> None:
    combined = {"faithfulness": 0.70}
    baseline = {"faithfulness": 0.90}
    failures = [{"metric": "faithfulness", "value": 0.70, "reason": "below absolute floor 0.85"}]
    comment = build_pr_comment(combined, baseline, failures=failures, mode="pull_request")
    assert "FAIL" in comment
    assert "faithfulness" in comment
    assert "below absolute floor" in comment


# ---------------------------------------------------------------------------
# build_html_report
# ---------------------------------------------------------------------------


def test_build_html_report_pass_badge() -> None:
    html = build_html_report({"faithfulness": 0.91}, failures=[])
    assert "PASS" in html
    assert "#2da44e" in html  # green badge color
    assert "faithfulness" in html


def test_build_html_report_fail_badge_and_table() -> None:
    failures = [{"metric": "faithfulness", "value": 0.70, "reason": "below floor"}]
    html = build_html_report({"faithfulness": 0.70}, failures=failures)
    assert "FAIL" in html
    assert "#cf222e" in html  # red badge color
    assert "Threshold Failures" in html


# ---------------------------------------------------------------------------
# is_improved (drives the baseline-bump PR via GITHUB_OUTPUT)
# ---------------------------------------------------------------------------


def test_metric_missing_from_baseline_is_not_an_improvement() -> None:
    combined = {"promptfoo_pass_rate": 0.95, "extraction_f1": 0.95}
    baseline = {"extraction_f1": 0.95}
    assert is_improved(combined, baseline, []) is False


def test_real_improvement_over_stored_baseline_is_detected() -> None:
    assert is_improved({"extraction_f1": 0.97}, {"extraction_f1": 0.95}, []) is True
    assert is_improved({"extraction_f1": 0.955}, {"extraction_f1": 0.95}, []) is False


def test_failures_block_improvement() -> None:
    failures = [{"metric": "faithfulness", "value": 0.1, "reason": "x"}]
    assert is_improved({"extraction_f1": 0.99}, {"extraction_f1": 0.9}, failures) is False


def test_flat_floored_metrics_read_from_accepted_baseline() -> None:
    data = {"promptfoo_pass_rate": 0.9, "faithfulness": 0.88, "overall_score": 0.95, "junk": "x"}
    assert extract_flat_floored_metrics(data) == {
        "promptfoo_pass_rate": 0.9,
        "faithfulness": 0.88,
    }
    assert extract_flat_floored_metrics(None) == {}


def test_main_writes_improved_false_when_baseline_lacks_promptfoo(tmp_path: Path, monkeypatch) -> None:
    from scripts import eval_gate

    (tmp_path / "pf.json").write_text(
        json.dumps({"results": {"stats": {"successes": 19, "failures": 1}}})
    )
    (tmp_path / "ragas.json").write_text(
        json.dumps(
            {"metrics": {"faithfulness": 0.9, "answer_relevancy": 0.9, "context_precision": 0.9}}
        )
    )
    (tmp_path / "judge.json").write_text(json.dumps({"pass_rate": 0.9, "avg_scores": {}}))
    (tmp_path / "replay.json").write_text(json.dumps({"field_acc_combined": 0.95}))
    (tmp_path / "base.json").write_text(json.dumps({"overall_score": 0.95}))
    gh_out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setattr(eval_gate, "VARIANCE_BASELINE_PATH", tmp_path / "none.json")
    argv = [
        "eval_gate.py",
        "--promptfoo", str(tmp_path / "pf.json"),
        "--ragas", str(tmp_path / "ragas.json"),
        "--judge", str(tmp_path / "judge.json"),
        "--replay", str(tmp_path / "replay.json"),
        "--baseline", str(tmp_path / "base.json"),
        "--out", str(tmp_path / "out" / "scores.json"),
        "--report", str(tmp_path / "out" / "r.html"),
    ]
    monkeypatch.setattr("sys.argv", argv)
    eval_gate.main()
    assert "improved=false" in gh_out.read_text()
