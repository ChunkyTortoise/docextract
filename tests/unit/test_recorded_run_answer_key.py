"""The paid run must not start on an answer key that a perfect extraction cannot match."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from scripts import recorded_run

GOOD = {
    "id": "good",
    "split": "x",
    "doc_type": "invoice",
    "weight": 1.0,
    "input_text": "INVOICE 1 total 5",
    "expected": {"invoice_number": "1", "total_amount": 5, "line_items": [{"total": 5}]},
    "critical_fields": ["total_amount"],
}


def case(name, **expected):
    return GOOD | {"id": name, "expected": GOOD["expected"] | expected}


def test_a_key_in_the_shape_of_the_schema_has_no_problems():
    assert recorded_run.answer_key_problems([GOOD]) == []


@pytest.mark.parametrize(
    "bad",
    [
        case("renamed-field", vendor="Acme"),
        case("renamed-row-field", line_items=[{"amount": 5}]),
        case("wrong-type", total_amount="five dollars"),
        GOOD | {"id": "unknown-type", "doc_type": "letter"},
    ],
    ids=lambda c: c["id"],
)
def test_a_key_that_cannot_score_full_marks_is_named(bad):
    [problem] = recorded_run.answer_key_problems([GOOD, bad])
    assert bad["id"] in problem


async def test_run_refuses_a_bad_answer_key_before_any_request(tmp_path, monkeypatch):
    """The bad case is past --limit: a smoke run spends money towards the same full run."""
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps([GOOD, case("renamed-field", vendor="Acme")]))
    monkeypatch.setattr(recorded_run, "DATASET", dataset)
    monkeypatch.setattr(recorded_run, "REPO", tmp_path)
    monkeypatch.setattr(recorded_run.settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(recorded_run, "git_state", lambda: {"commit": "abc", "dirty": False})
    requests = []
    http = __import__("sys").modules[
        recorded_run.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]
    ]

    def refuse(request):
        requests.append(request)
        return http.Response(400, json={})

    with pytest.raises(ValueError, match="renamed-field"):
        await recorded_run.run(
            output=tmp_path / "run",
            ledger=tmp_path / "ledger.json",
            max_usd=Decimal("5"),
            limit=1,
            transport=http.MockTransport(refuse),
        )
    assert requests == []
    assert not (tmp_path / "run").exists()
    assert not (tmp_path / "ledger.json").exists()
