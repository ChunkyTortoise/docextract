"""Score a saved recorded run again with today's scorer. No model call, no key, no install.

The run's own report.json stays as it was written. This reads the saved answers, scores them, and
reads the confidence the model gave from the saved raw responses.

    python3 scripts/rescore_recorded.py docs/evidence/recorded-sonnet-5-6-iso-dates/full
    python3 scripts/rescore_recorded.py RUN --write    (save RUN/rescored.json)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from autoresearch.eval import (  # noqa: E402
    CaseResult,
    brier_score,
    calibration_curve,
    critical_exact,
    reported_confidence,
    score_extraction,
    score_fields,
)

DATASET = REPO / "autoresearch" / "eval_dataset_72.json"
CONFIDENCE_FIELD = "extraction_confidence"  # as in app/services/claude_extractor.py


def _read(path: Path) -> Any:
    return json.loads(path.read_text())


def confidence_from_raw(run: Path, raw_files: list[str]) -> float | None:
    """The confidence in the last extraction answer, or None when no answer has one."""
    found = None
    for name in raw_files:
        try:
            body = json.loads(_read(run / name).get("response_body") or "{}")
        except json.JSONDecodeError:
            continue
        for block in body.get("content") or []:
            answer = block.get("input")
            if isinstance(answer, dict) and CONFIDENCE_FIELD in answer:
                found = reported_confidence(answer[CONFIDENCE_FIELD])
    return found


def rescore(run: Path) -> dict[str, Any]:
    cases = {case["id"]: case for case in _read(DATASET)}
    before = _read(run / "report.json")
    results: list[CaseResult] = []
    changed = []
    for row in before["per_case"]:
        case = cases[row["id"]]
        prediction = _read(run / "predictions" / f"{row['id']}.json")
        # A failed case earns nothing, as in the run itself.
        answer = {} if prediction["error"] else prediction["parsed_extraction"]
        scoring = (answer, case["expected"], case["critical_fields"])
        exact, critical = critical_exact(score_fields(*scoring))
        if prediction["error"]:
            exact = 0
        score = 0.0 if prediction["error"] else score_extraction(*scoring)
        results.append(
            CaseResult(
                case_id=row["id"],
                doc_type=case["doc_type"],
                score=score,
                weight=case["weight"],
                completeness=0.0,
                hallucination_count=0,
                format_valid=not prediction["error"],
                confidence=confidence_from_raw(run, row["raw_files"]),
                critical_exact=exact,
                critical_total=critical,
            )
        )
        if abs(score - row["score"]) > 1e-9:
            changed.append({"id": row["id"], "before": row["score"], "after": score})
    brier = brier_score(results)
    weight = sum(r.weight for r in results)
    return {
        "model": before["model"],
        "case_count": len(results),
        "field_score_when_run": before["field_score_all_attempts"],
        "field_score_all_attempts": round(sum(r.score * r.weight for r in results) / weight, 4),
        "changed_cases": changed,
        "critical_fields_exact": sum(r.critical_exact for r in results),
        "critical_fields": sum(r.critical_total for r in results),
        "cases_with_reported_confidence": sum(r.confidence is not None for r in results),
        "brier_score": None if brier is None else round(brier, 4),
        "calibration": calibration_curve(results),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="run directory with report.json")
    parser.add_argument("--write", action="store_true", help="save RUN/rescored.json")
    args = parser.parse_args(argv)
    text = json.dumps(rescore(args.run), indent=2) + "\n"
    if args.write:
        (args.run / "rescored.json").write_text(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
