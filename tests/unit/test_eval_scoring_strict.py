"""The scorer must take credit away for missing, extra and invented values."""

from __future__ import annotations

import itertools
import random

import pytest

from autoresearch.eval import _score_list, _score_list_item, score_extraction, score_fields

ROW = {"description": "Widget", "quantity": 2.0, "total": 100.0}
OTHER = {"description": "Gadget", "quantity": 1.0, "total": 40.0}


def test_missing_duplicate_row_scores_below_one() -> None:
    assert _score_list([ROW], [ROW, ROW]) == pytest.approx(0.5)


def test_extra_row_scores_below_one() -> None:
    assert _score_list([ROW, OTHER], [ROW]) == pytest.approx(0.5)


def test_rows_invented_against_an_empty_list_score_zero() -> None:
    assert _score_list([ROW], []) == 0.0
    assert score_extraction({"n": "A", "items": [ROW]}, {"n": "A", "items": []}, []) < 1.0


def test_unexpected_field_scores_below_one() -> None:
    expected = {"invoice_number": "INV-1"}
    got = {"invoice_number": "INV-1", "purchase_order": "PO-9"}
    assert score_extraction(got, expected, []) == pytest.approx(0.5)


def test_value_invented_where_null_was_expected_scores_zero() -> None:
    assert score_extraction({"due_date": "2026-01-01"}, {"due_date": None}, []) == 0.0


@pytest.mark.parametrize("blank", [None, "", "  ", [], {}, [{"description": None}]])
def test_blank_values_are_not_invented_values(blank) -> None:
    expected = {"number": "A", "notes": None, "items": []}
    assert score_extraction({"number": "A", "notes": blank, "items": blank}, expected, []) == 1.0
    assert score_extraction({**expected, "surprise": blank}, expected, []) == 1.0


def test_zero_and_false_are_values_not_blanks() -> None:
    assert score_extraction({"tax": 0}, {"tax": None}, []) == 0.0
    assert score_extraction({"paid": False}, {"paid": None}, []) == 0.0


def test_row_with_an_unexpected_or_invented_value_scores_below_one() -> None:
    assert _score_list_item({**ROW, "sku": "X1"}, ROW) == pytest.approx(0.75)
    assert _score_list_item({**ROW, "sku": "X1"}, {**ROW, "sku": None}) == pytest.approx(0.75)


def test_one_extracted_row_cannot_match_two_expected_rows() -> None:
    near = {**ROW, "total": 999.0}
    assert _score_list([ROW, OTHER], [ROW, near]) < 1.0


def test_matching_picks_the_best_total_not_the_first_best_pair() -> None:
    # Greedy pairing takes a-x (1.0) and leaves b-y (0.0); the best total is a-y plus b-x.
    a, b = {"p": 1, "q": 1, "r": 1}, {"p": 1, "q": 1, "r": 9}
    x, y = {"p": 1, "q": 1, "r": 1}, {"p": 7, "q": 1, "r": 1}
    best = (_score_list_item(y, a) + _score_list_item(x, b)) / 2
    other = (_score_list_item(x, a) + _score_list_item(y, b)) / 2
    assert _score_list([x, y], [a, b]) == pytest.approx(max(best, other))


def test_matching_agrees_with_brute_force() -> None:
    rng = random.Random(7)
    for _ in range(150):
        exp = [{k: rng.randint(1, 3) for k in "abc"} for _ in range(rng.randint(1, 5))]
        got = [{k: rng.randint(1, 3) for k in "abc"} for _ in range(rng.randint(1, 5))]
        short, long_, flip = (exp, got, False) if len(exp) <= len(got) else (got, exp, True)
        best = max(
            sum(
                _score_list_item(s, item) if flip else _score_list_item(item, s)
                for s, item in zip(short, perm, strict=True)
            )
            for perm in itertools.permutations(long_, len(short))
        )
        assert _score_list(got, exp) == pytest.approx(best / len(long_))


def test_lists_of_plain_values_are_scored() -> None:
    assert _score_list(["MMR", "Tdap"], ["Tdap", "MMR"]) == 1.0
    assert _score_list(["MMR"], ["MMR", "Tdap"]) == pytest.approx(0.5)
    assert _score_list(["not a row"], [ROW]) == 0.0


def test_field_scores_recompose_to_the_total() -> None:
    got = {"a": "x", "b": "zzz", "extra": 1}
    fields = score_fields(got, {"a": "x", "b": "y"}, ["a"])
    assert [(f.name, f.weight) for f in fields] == [("a", 2.0), ("b", 1.0), ("extra", 1.0)]
    total = sum(f.weight * f.score for f in fields) / sum(f.weight for f in fields)
    assert score_extraction(got, {"a": "x", "b": "y"}, ["a"]) == pytest.approx(total)
