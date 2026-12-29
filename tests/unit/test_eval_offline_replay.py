"""The offline replay scorer drives the public Eval Gate badge, so it must stay green
and deterministic with zero network. These tests lock that contract, and they fail when
the committed per-case results in docs/replay-results.md are out of date."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

from scripts import eval_offline_replay as replay

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "eval_offline_replay.py"

# Keys the summary had before per_case was added; chart, gate and Space code read these.
SUMMARY_KEYS = {
    "corpus_cases",
    "replayed",
    "pending_fixtures",
    "pending_ids_sample",
    "field_acc_combined",
    "field_acc_golden",
    "field_acc_adversarial",
    "critical_fields_exact",
    "critical_fields",
    "baseline_score",
    "floor",
    "per_doc_type",
}


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        cwd=str(REPO),
    )


def _render_current() -> str:
    rows, pending, corpus_cases = replay.score_fixtures()
    summary = replay.build_summary(rows, pending, corpus_cases, replay.DEFAULT_FLOOR)
    return replay.render_doc(rows, summary)


def test_offline_replay_passes_deterministically() -> None:
    """Default invocation passes and reproduces the ~0.862 baseline score, no API key."""
    r = _run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS" in r.stdout
    summary = json.loads((REPO / "eval_artifacts" / "offline_replay.json").read_text())
    assert summary["replayed"] >= 28
    assert summary["field_acc_combined"] == 0.8622
    assert summary["field_acc_combined"] >= summary["floor"]


def test_offline_replay_fails_below_floor() -> None:
    """An impossibly high floor must fail closed (regression guard works)."""
    r = _run("--floor", "0.999")
    assert r.returncode == 1
    assert "FAIL" in r.stdout


def test_offline_replay_fails_if_corpus_shrinks() -> None:
    """Requiring more fixtures than exist must fail (corpus cannot silently shrink)."""
    r = _run("--min-cases", "9999")
    assert r.returncode == 1
    assert "FAIL" in r.stdout


def test_committed_doc_matches_current_fixtures() -> None:
    assert replay.DOC_PATH.read_text() == _render_current()


def test_doc_lists_each_replayed_fixture_once_and_is_hook_clean() -> None:
    doc = _render_current()
    rows, _, _ = replay.score_fixtures()
    per_case_section = doc.split("## Per case")[1].split("## Fields that lost credit")[0]
    for row in rows:
        assert per_case_section.count(f"| `{row['id']}` |") == 1
    # The trailing-whitespace and end-of-file-fixer hooks must have nothing to rewrite.
    assert all(line == line.rstrip() for line in doc.split("\n"))
    assert doc.endswith("\n") and not doc.endswith("\n\n")
    assert str(REPO) not in doc


def test_check_mode_passes_on_the_committed_doc(capsys) -> None:
    assert replay.main(["--check"]) == 0
    assert "OK" in capsys.readouterr().out


def test_check_mode_detects_a_stale_doc(tmp_path, monkeypatch, capsys) -> None:
    stale = tmp_path / "replay-results.md"
    stale.write_text("# old\n")
    monkeypatch.setattr(replay, "DOC_PATH", stale)
    assert replay.main(["--check"]) == 1
    assert "STALE" in capsys.readouterr().out
    assert stale.read_text() == "# old\n"


def test_check_mode_detects_a_missing_doc_and_writes_nothing(tmp_path, monkeypatch, capsys) -> None:
    missing = tmp_path / "replay-results.md"
    out = tmp_path / "artifact.json"
    monkeypatch.setattr(replay, "DOC_PATH", missing)
    assert replay.main(["--check", "--out", str(out)]) == 1
    assert "STALE" in capsys.readouterr().out
    assert not missing.exists()
    assert not out.exists()


def test_write_doc_then_check_round_trips(tmp_path, monkeypatch, capsys) -> None:
    doc = tmp_path / "replay-results.md"
    monkeypatch.setattr(replay, "DOC_PATH", doc)
    assert replay.main(["--write-doc", "--out", str(tmp_path / "artifact.json")]) == 0
    assert doc.read_text() == _render_current()
    assert replay.main(["--check"]) == 0
    capsys.readouterr()


def test_out_artifact_keeps_summary_keys_and_adds_sorted_per_case(tmp_path, capsys) -> None:
    out = tmp_path / "r.json"
    assert replay.main(["--out", str(out)]) == 0
    stdout = capsys.readouterr().out
    artifact = json.loads(out.read_text())

    assert SUMMARY_KEYS <= set(artifact)
    per_case = artifact["per_case"]
    assert len(per_case) == artifact["replayed"]
    assert len({c["id"] for c in per_case}) == len(per_case)
    assert all(set(c) == {"id", "split", "doc_type", "weight", "score"} for c in per_case)
    assert per_case == sorted(per_case, key=lambda c: (c["score"], c["id"]))

    # stdout keeps the summary block without per_case, names the weakest fixtures, ends on PASS.
    printed = json.loads(stdout[: stdout.index("\n}\n") + 2])
    assert set(printed) == SUMMARY_KEYS
    assert printed == {key: artifact[key] for key in SUMMARY_KEYS}
    lowest_line = next(line for line in stdout.splitlines() if line.startswith("Lowest-scoring"))
    for case in per_case[: replay.LOWEST_SHOWN]:
        assert f"{case['id']} {case['score']:.4f}" in lowest_line
    assert "docs/replay-results.md" in lowest_line
    last_line = stdout.rstrip("\n").splitlines()[-1]
    assert last_line.startswith(
        f"PASS: replayed {artifact['replayed']}/{artifact['corpus_cases']} corpus cases"
    )
    assert chr(0x2014) not in stdout  # em-dash


def test_field_scores_recompose_to_the_case_score() -> None:
    """Critical fields count twice; the weighted mean of field scores is the case score."""
    rows, _, _ = replay.score_fixtures()
    assert rows
    for row in rows:
        weights = [2.0 if f["critical"] else 1.0 for f in row["fields"]]
        total = sum(w * f["score"] for w, f in zip(weights, row["fields"], strict=True))
        assert math.isclose(total / sum(weights), row["score"], abs_tol=1e-12), row["id"]


def test_lost_credit_section_matches_the_field_scores() -> None:
    rows, _, _ = replay.score_fixtures()
    lost_section = _render_current().split("## Fields that lost credit")[1]
    for row in rows:
        for f in row["fields"]:
            listed = f"| `{row['id']}` | `{f['field']}` |" in lost_section
            assert listed == (f["score"] < 1.0), (row["id"], f["field"])


def test_cells_escape_pipes_truncate_and_count_lists() -> None:
    assert replay._cell([1, 2, 3]) == "list: 3 items"
    assert replay._cell(["only"]) == "list: 1 item"
    assert "\\|" in replay._cell("a|b") and "a|b" not in replay._cell("a|b")
    long_cell = replay._cell("x" * 200)
    assert long_cell.endswith("...`")
    assert len(long_cell) == replay.CELL_LIMIT + len("...") + 2
    assert replay._cell("tick`tock").startswith("`` ")
