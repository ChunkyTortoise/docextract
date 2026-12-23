"""Every stored prediction is checked against the production schema for its type."""

from __future__ import annotations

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
