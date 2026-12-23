"""Every stored prediction is checked against the production schema for its type."""

from __future__ import annotations

import json

import pytest

from scripts import eval_schema_replay as schema_replay


def test_only_the_named_known_failure_fails_the_schema(capsys) -> None:
    assert schema_replay.main([]) == 0
    assert "schema_valid: 27 of 28" in capsys.readouterr().out
    failed = {r["id"] for r in schema_replay.check_fixtures() if not r["schema_valid"]}
    assert failed == set(schema_replay.KNOWN_FAILURES) == {"invoice_02"}


@pytest.mark.parametrize("known", [{}, {"invoice_02": "x", "invoice_01": "x"}])
def test_new_failure_or_stale_known_failure_exits_nonzero(monkeypatch, known) -> None:
    monkeypatch.setattr(schema_replay, "KNOWN_FAILURES", known)
    assert schema_replay.main([]) == 1


def test_a_missing_fixture_cannot_pass(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(schema_replay, "FIXTURE_DIR", tmp_path)
    monkeypatch.setattr(schema_replay, "KNOWN_FAILURES", {})
    assert schema_replay.main([]) == 1


@pytest.mark.parametrize("stored", [{}, {"parsed_extraction": {}}, {"parsed_extraction": None}])
def test_an_empty_prediction_cannot_pass(monkeypatch, tmp_path, stored, capsys) -> None:
    # Every schema field is optional, so an empty prediction would validate.
    for path in schema_replay.FIXTURE_DIR.glob("*.json"):
        (tmp_path / path.name).write_text(path.read_text())
    (tmp_path / "invoice_01.json").write_text(json.dumps(stored))
    monkeypatch.setattr(schema_replay, "FIXTURE_DIR", tmp_path)
    assert schema_replay.main([]) == 1
    assert "new schema failures: invoice_01" in capsys.readouterr().out
