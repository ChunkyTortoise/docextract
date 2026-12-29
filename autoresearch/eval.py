"""Autoresearch eval harness: load dataset, run extraction, score against ground truth.

Usage:
    python -m autoresearch.eval [--prompts PATH] [--dry-run] [--golden]

Exit codes:
    0  — eval completed, score printed to stdout
    1  — eval failed (API error, bad config, etc.)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

# Allow running from repo root without installing the package
sys.path.insert(0, str(Path(__file__).parent.parent))

DATASET_PATH = Path(__file__).parent / "eval_dataset.json"
RESULTS_PATH = Path(__file__).parent / "results.tsv"


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------


def _levenshtein(a: str, b: str) -> int:
    """Compute edit distance between two strings."""
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            curr[j] = min(
                prev[j] + 1,
                curr[j - 1] + 1,
                prev[j - 1] + (0 if ca == cb else 1),
            )
        prev = curr
    return prev[len(b)]


def _string_similarity(a: str, b: str) -> float:
    """Normalized Levenshtein similarity (0.0–1.0)."""
    if not a and not b:
        return 1.0
    max_len = max(len(a), len(b))
    if max_len == 0:
        return 1.0
    return 1.0 - _levenshtein(a, b) / max_len


def _is_blank(value: Any) -> bool:
    """True when a value says nothing: null, blank text, or a container of only blanks."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return all(_is_blank(v) for v in value.values())
    if isinstance(value, list):
        return all(_is_blank(v) for v in value)
    return False


def _same_number(extracted: Any, expected: float) -> bool:
    """True when the two numbers are equal, apart from what float arithmetic adds."""
    try:
        return abs(float(extracted) - expected) < 1e-6
    except (TypeError, ValueError, OverflowError):
        return False


def _score_scalar(extracted: Any, expected: Any) -> float:
    """Score a single non-list field."""
    if expected is None:
        return 1.0 if _is_blank(extracted) else 0.0  # a value where null was expected is invented

    if extracted is None:
        return 0.0  # null when expected

    # A number is right or wrong: a total that is 1% off is a wrong total.
    if isinstance(expected, int | float):
        return 1.0 if _same_number(extracted, expected) else 0.0

    # String comparison
    return _string_similarity(str(extracted).strip(), str(expected).strip())


def _score_list_item(extracted_item: Any, expected_item: Any) -> float:
    """Score one list item against one expected item.

    Each expected non-null value counts once. A value the expected row leaves null or
    does not have counts as one more wrong value.
    """
    if not isinstance(expected_item, dict):
        return _score_scalar(extracted_item, expected_item)
    if not isinstance(extracted_item, dict):
        return 1.0 if not expected_item and _is_blank(extracted_item) else 0.0

    scores = [
        _score_scalar(extracted_item.get(key), exp_val)
        for key, exp_val in expected_item.items()
        if exp_val is not None
    ]
    scores += [
        0.0
        for key, ext_val in extracted_item.items()
        if expected_item.get(key) is None and not _is_blank(ext_val)
    ]
    if not scores:
        return 0.0 if expected_item else 1.0
    return sum(scores) / len(scores)


def _best_assignment_total(scores: list[list[float]]) -> float:
    """Largest total from pairing each row with at most one column (Hungarian method).

    Needs len(rows) <= len(columns). Kept in the standard library so the replay runs
    with no install.
    """
    n, m = len(scores), len(scores[0])
    row_potential = [0.0] * (n + 1)
    col_potential = [0.0] * (m + 1)
    row_of_col = [0] * (m + 1)  # 1-based row matched to each column; 0 means free
    for row in range(1, n + 1):
        row_of_col[0] = row
        col = 0
        slack = [float("inf")] * (m + 1)
        came_from = [0] * (m + 1)
        used = [False] * (m + 1)
        while row_of_col[col]:
            used[col] = True
            current, delta, next_col = row_of_col[col], float("inf"), 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                reduced = -scores[current - 1][j - 1] - row_potential[current] - col_potential[j]
                if reduced < slack[j]:
                    slack[j], came_from[j] = reduced, col
                if slack[j] < delta:
                    delta, next_col = slack[j], j
            for j in range(m + 1):
                if used[j]:
                    row_potential[row_of_col[j]] += delta
                    col_potential[j] -= delta
                else:
                    slack[j] -= delta
            col = next_col
        while col:
            row_of_col[col] = row_of_col[came_from[col]]
            col = came_from[col]
    return sum(scores[row_of_col[j] - 1][j - 1] for j in range(1, m + 1) if row_of_col[j])


def _score_list(extracted: Any, expected: list) -> float:
    """One-to-one row matching with the best total, divided by the longer list's length.

    A missing row and an extra row each cost a full row. Blank extracted rows are ignored.
    """
    if not expected:
        return 1.0 if _is_blank(extracted) else 0.0
    if not isinstance(extracted, list):
        return 0.0
    rows = [row for row in extracted if not _is_blank(row)]
    if not rows:
        return 0.0

    scores = [[_score_list_item(ext, exp) for ext in rows] for exp in expected]
    if len(expected) > len(rows):
        scores = [list(col) for col in zip(*scores, strict=True)]
    return _best_assignment_total(scores) / max(len(expected), len(rows))


class FieldScore(NamedTuple):
    name: str
    weight: float
    score: float


def score_fields(
    extracted: dict[str, Any], expected: dict[str, Any], critical_fields: list[str]
) -> list[FieldScore]:
    """Score every expected field, then add each unexpected non-blank field as wrong."""
    fields = []
    for key, exp_val in expected.items():
        weight = 2.0 if key in critical_fields else 1.0
        scorer = _score_list if isinstance(exp_val, list) else _score_scalar
        fields.append(FieldScore(key, weight, scorer(extracted.get(key), exp_val)))
    for key, ext_val in extracted.items():
        if key not in expected and not _is_blank(ext_val):
            fields.append(FieldScore(key, 1.0, 0.0))
    return fields


def critical_exact(fields: list[FieldScore]) -> tuple[int, int]:
    """(critical fields that are exactly right, critical fields). No partial credit."""
    critical = [f for f in fields if f.weight > 1.0]
    return sum(f.score == 1.0 for f in critical), len(critical)


def score_extraction(
    extracted: dict[str, Any], expected: dict[str, Any], critical_fields: list[str]
) -> float:
    """Compute the weighted field score.

    Critical fields weighted 2x. Returns scalar 0.0 to 1.0.
    """
    fields = score_fields(extracted, expected, critical_fields)
    total_weight = sum(f.weight for f in fields)
    if total_weight == 0:
        return 0.0
    return sum(f.weight * f.score for f in fields) / total_weight


# ---------------------------------------------------------------------------
# Dataset loading
# ---------------------------------------------------------------------------


def load_dataset(path: Path = DATASET_PATH) -> list[dict]:
    with open(path) as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# CaseResult dataclass
# ---------------------------------------------------------------------------


@dataclass
class CaseResult:
    case_id: str
    doc_type: str
    score: float
    weight: float
    completeness: float
    hallucination_count: int
    format_valid: bool
    confidence: float | None = None  # reported by the model (0.0-1.0); None when it gave none
    model: str = ""  # model used for extraction
    input_tokens: int = 0
    output_tokens: int = 0
    critical_exact: int = 0  # critical fields exactly right
    critical_total: int = 0


# ---------------------------------------------------------------------------
# Enhanced scoring functions
# ---------------------------------------------------------------------------


def score_completeness(extracted: dict[str, Any], expected: dict[str, Any]) -> float:
    """Ratio of expected fields that are non-null in extracted output."""
    if not expected:
        return 1.0
    non_null_expected = [k for k, v in expected.items() if v is not None and v != []]
    if not non_null_expected:
        return 1.0
    filled = sum(1 for k in non_null_expected if extracted.get(k) is not None)
    return filled / len(non_null_expected)


def detect_hallucinations(
    extracted: dict[str, Any],
    expected: dict[str, Any],
    input_text: str,
) -> list[str]:
    """Return list of fields where extracted value is not in expected or input.

    A hallucination is a field present in extracted output but whose value
    cannot be found in expected OR in the input_text.
    """
    hallucinations = []
    for key, val in extracted.items():
        if val is None or val == [] or isinstance(val, list):
            continue
        str_val = str(val).strip()
        if not str_val:
            continue
        # Not hallucinated if present in expected
        exp_val = expected.get(key)
        if exp_val is not None and str(exp_val).strip() == str_val:
            continue
        # Not hallucinated if value appears in input text
        if str_val.lower() in input_text.lower():
            continue
        # Check if any reasonable substring appears in input
        if len(str_val) > 3 and any(
            word.lower() in input_text.lower() for word in str_val.split() if len(word) > 3
        ):
            continue
        hallucinations.append(key)
    return hallucinations


def validate_response_format(extracted: dict[str, Any], doc_type: str) -> bool:
    """Validate extracted dict against the Pydantic schema for doc_type."""
    from app.schemas.document_types import DOCUMENT_TYPE_MAP

    schema_class = DOCUMENT_TYPE_MAP.get(doc_type)
    if schema_class is None:
        return True  # unknown doc type — skip validation
    try:
        schema_class.model_validate(extracted)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Brier score & calibration
# ---------------------------------------------------------------------------


def reported_confidence(value: Any) -> float | None:
    """The value as a confidence, or None when it is not a number from 0 to 1."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0.0 <= value <= 1.0 else None


def brier_score(case_results: list[CaseResult]) -> float | None:
    """Compute Brier score: mean((confidence - actual_accuracy)^2).

    Lower is better. 0.0 = perfect calibration. Max = 1.0.
    Cases with no reported confidence are left out. None when no case has one.
    """
    gaps = [r.confidence - r.score for r in case_results if r.confidence is not None]
    return sum(gap**2 for gap in gaps) / len(gaps) if gaps else None


def calibration_curve(
    case_results: list[CaseResult],
    n_bins: int = 5,
) -> list[dict[str, float]]:
    """Compute calibration curve data: predicted confidence bins vs actual accuracy.

    Returns list of dicts with keys: bin_lower, bin_upper, avg_confidence, avg_accuracy, count.
    """
    scored = [(r.confidence, r.score) for r in case_results if r.confidence is not None]
    if not scored:
        return []

    bin_width = 1.0 / n_bins
    bins: list[dict[str, float]] = []

    for i in range(n_bins):
        lower = i * bin_width
        upper = (i + 1) * bin_width
        in_bin = [
            (confidence, score)
            for confidence, score in scored
            if lower <= confidence < upper or (i == n_bins - 1 and confidence == 1.0)
        ]
        if in_bin:
            bins.append(
                {
                    "bin_lower": round(lower, 2),
                    "bin_upper": round(upper, 2),
                    "avg_confidence": round(sum(c for c, _ in in_bin) / len(in_bin), 4),
                    "avg_accuracy": round(sum(s for _, s in in_bin) / len(in_bin), 4),
                    "count": len(in_bin),
                }
            )
    return bins


# ---------------------------------------------------------------------------
# Model cost/accuracy comparison
# ---------------------------------------------------------------------------


def model_comparison_table(case_results: list[CaseResult]) -> list[dict[str, Any]]:
    """Generate per-model, per-doc-type comparison table.

    Returns list of dicts with: model, doc_type, accuracy, avg_confidence,
    avg_input_tokens, avg_output_tokens, est_cost_usd (None when the model has no price).
    """
    # Imported here so the offline replay, which never calls this, stays standard library only.
    from app.services.cost_tracker import COST_PER_1K_TOKENS

    buckets: dict[tuple[str, str], list[CaseResult]] = {}
    for r in case_results:
        key = (r.model or "unknown", r.doc_type)
        buckets.setdefault(key, []).append(r)

    rows: list[dict[str, Any]] = []
    for (model, doc_type), results in sorted(buckets.items()):
        n = len(results)
        avg_score = sum(r.score for r in results) / n
        confidences = [r.confidence for r in results if r.confidence is not None]
        avg_in = sum(r.input_tokens for r in results) / n
        avg_out = sum(r.output_tokens for r in results) / n

        pricing = COST_PER_1K_TOKENS.get(model)
        est_cost = None
        if pricing is not None:
            per_1k = avg_in * float(pricing["input"]) + avg_out * float(pricing["output"])
            est_cost = round(per_1k / 1000, 6)

        rows.append(
            {
                "model": model,
                "doc_type": doc_type,
                "count": n,
                "accuracy": round(avg_score, 4),
                "avg_confidence": round(sum(confidences) / len(confidences), 4)
                if confidences
                else None,
                "avg_input_tokens": round(avg_in),
                "avg_output_tokens": round(avg_out),
                "est_cost_usd": est_cost,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Dry-run mock extraction
# ---------------------------------------------------------------------------


def _mock_extraction(case: dict) -> dict[str, Any]:
    """Return a plausible but imperfect extraction for dry-run mode."""
    expected = case["expected"]
    mock: dict[str, Any] = {}
    for key, val in expected.items():
        if isinstance(val, list):
            # Return items with half the fields filled
            mock_items = []
            for item in val:
                mock_item = {k: v for i, (k, v) in enumerate(item.items()) if i % 2 == 0}
                mock_items.append(mock_item)
            mock[key] = mock_items
        elif isinstance(val, int | float):
            mock[key] = val  # perfect numeric match
        elif isinstance(val, str) and len(val) > 4:
            mock[key] = val[:-2] + "XX"  # slight string degradation
        else:
            mock[key] = val
    return mock


# ---------------------------------------------------------------------------
# Eval runner
# ---------------------------------------------------------------------------


async def run_eval(
    dataset: list[dict],
    dry_run: bool = False,
    golden: bool = False,
    semaphore_limit: int = 3,
) -> tuple[float, list[CaseResult]]:
    """Run all eval cases, return (weighted mean accuracy score, list of CaseResult)."""
    from app.services.claude_extractor import extract

    sem = asyncio.Semaphore(semaphore_limit)

    async def _eval_case(case: dict) -> tuple[float, float, CaseResult]:
        """Returns (score, weight, CaseResult)."""
        async with sem:
            if golden:
                from autoresearch.fixtures import load_golden_response

                fixture = load_golden_response(case["id"])
                if fixture is None:
                    import sys

                    print(f"WARNING: no golden fixture for {case['id']}, skipping", file=sys.stderr)
                    cr = CaseResult(
                        case_id=case["id"],
                        doc_type=case["doc_type"],
                        score=0.0,
                        weight=case.get("weight", 1.0),
                        completeness=0.0,
                        hallucination_count=0,
                        format_valid=True,
                    )
                    return 0.0, case.get("weight", 1.0), cr
                extracted = fixture["parsed_extraction"]
            elif dry_run:
                extracted = _mock_extraction(case)
            else:
                result = await extract(case["input_text"], case["doc_type"])
                extracted = result.data

        score = score_extraction(extracted, case["expected"], case["critical_fields"])
        exact, critical = critical_exact(
            score_fields(extracted, case["expected"], case["critical_fields"])
        )
        completeness = score_completeness(extracted, case["expected"])
        hallucinations = detect_hallucinations(extracted, case["expected"], case["input_text"])
        format_valid = validate_response_format(extracted, case["doc_type"])

        # Extract model/token metadata from golden fixture if available
        model_name = ""
        input_tokens = 0
        output_tokens = 0
        confidence = None

        if golden:
            model_name = fixture.get("model", "")
            confidence = reported_confidence(fixture.get("confidence"))
        elif not dry_run:
            model_name = getattr(result, "model", "")
            input_tokens = getattr(result, "input_tokens", 0)
            output_tokens = getattr(result, "output_tokens", 0)
            # A failed extraction has no response, and its confidence is a placeholder.
            if result.raw_response:
                confidence = reported_confidence(result.confidence)

        cr = CaseResult(
            case_id=case["id"],
            doc_type=case["doc_type"],
            score=score,
            weight=case.get("weight", 1.0),
            completeness=completeness,
            hallucination_count=len(hallucinations),
            format_valid=format_valid,
            confidence=confidence,
            model=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            critical_exact=exact,
            critical_total=critical,
        )
        return score, case.get("weight", 1.0), cr

    tasks = [_eval_case(case) for case in dataset]
    results = await asyncio.gather(*tasks)

    total_score = sum(s * w for s, w, _ in results)
    total_weight = sum(w for _, w, _ in results)
    overall_score = total_score / total_weight if total_weight > 0 else 0.0
    case_results = [cr for _, _, cr in results]

    return overall_score, case_results


def _append_result(score: float, prompts_path: Path) -> None:
    """Append a result line to results.tsv."""
    import datetime

    timestamp = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    header_needed = not RESULTS_PATH.exists()
    with open(RESULTS_PATH, "a") as f:
        if header_needed:
            f.write("timestamp\tscore\tprompts_path\n")
        f.write(f"{timestamp}\t{score:.6f}\t{prompts_path}\n")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Docextract prompt eval harness")
    parser.add_argument(
        "--prompts",
        type=Path,
        default=None,
        help="Path to prompts.yaml (default: autoresearch/prompts.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use mock extractions instead of calling Claude API",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DATASET_PATH,
        help="Path to eval_dataset.json",
    )
    parser.add_argument(
        "--golden",
        action="store_true",
        help="Replay golden fixtures instead of calling API",
    )
    args = parser.parse_args()

    # Load dataset
    dataset = load_dataset(args.dataset)
    print(f"Loaded {len(dataset)} eval cases", file=sys.stderr)

    # Run eval
    score, case_results = asyncio.run(run_eval(dataset, dry_run=args.dry_run, golden=args.golden))

    prompts_path = args.prompts or (Path(__file__).parent / "prompts.yaml")
    _append_result(score, prompts_path)

    print(f"SCORE: {score:.6f}")


if __name__ == "__main__":
    main()
