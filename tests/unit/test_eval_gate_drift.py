"""The gate writes the real drift result for the scheduled run."""

from __future__ import annotations

import json

import pytest

from scripts import eval_gate


@pytest.mark.parametrize(
    ("score", "drifted"),
    [(0.95, "false"), (0.922, "false"), (0.918, "true"), (0.99, "false")],
)
def test_drift_flag_follows_the_drop_from_baseline(tmp_path, monkeypatch, score, drifted) -> None:
    out = tmp_path / "gh"
    (tmp_path / "replay.json").write_text(json.dumps({"field_acc_combined": score}))
    (tmp_path / "base.json").write_text(json.dumps({"overall_score": 0.95}))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(eval_gate, "VARIANCE_BASELINE_PATH", tmp_path / "none.json")
    argv = ["eval_gate.py"]
    for flag, name in {
        "promptfoo": "pf.json",
        "ragas": "ragas.json",
        "judge": "judge.json",
        "replay": "replay.json",
        "baseline": "base.json",
        "out": "scores.json",
        "report": "report.html",
    }.items():
        argv += [f"--{flag}", str(tmp_path / name)]
    monkeypatch.setattr("sys.argv", argv)
    # The other required metrics are missing, so the gate fails. That is not drift.
    with pytest.raises(SystemExit):
        eval_gate.main()
    assert f"drift_detected={drifted}" in out.read_text().splitlines()
