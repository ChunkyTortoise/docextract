"""The labels of the search measurement fit its documents (scripts/eval_search_index.py)."""

from __future__ import annotations

import json

import pytest

from scripts import eval_search_index as measure


@pytest.fixture(scope="module")
def texts() -> dict[str, str]:
    return measure.build_documents()


@pytest.fixture
def queries() -> list[dict[str, str]]:
    return json.loads((measure.DATA / "queries.json").read_text())["queries"]


def test_every_answer_stands_once_and_where_its_label_says(texts, queries):
    assert measure.check_labels(texts, queries) == []


def test_the_documents_are_the_same_on_every_run(texts):
    assert measure.build_documents() == texts


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"answer": "Nobody wrote this."}, "0 times"),
        ({"position": "late"}, "starts at"),
        ({"kind": "paraphrase", "question": "Is this parking bay mine?"}, "shares"),
    ],
)
def test_a_wrong_label_is_reported(texts, queries, change, problem):
    assert any(problem in p for p in measure.check_labels(texts, [{**queries[0], **change}]))


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://user@db.example.com/docextract_test_search",
        "postgresql+asyncpg://user@localhost/docextract",
    ],
)
def test_other_databases_are_refused(monkeypatch, capsys, url):
    monkeypatch.setattr("sys.argv", ["eval_search_index.py", "--database-url", url])
    monkeypatch.setattr(measure, "run", None)  # calling it would fail the test

    assert measure.main() == 2
    assert "Refusing" in capsys.readouterr().out
