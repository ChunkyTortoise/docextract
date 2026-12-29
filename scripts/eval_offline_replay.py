"""Deterministic offline eval: score committed golden_responses fixtures, no API key.

This is the CI badge driver. Live LLM eval (Ragas + LLM-judge) needs a paid API key
that isn't available on scheduled/push runs, so it cannot gate the public badge. This
script replays the committed `autoresearch/golden_responses/<id>.json` fixture
files against the ground-truth corpus using the SAME weighted scorer as the
baseline. It is fully deterministic and uses zero network.

Coverage note: the corpus is `eval_dataset_72.json` (72 cases). `scripts/benchmark.py`
writes this fixture shape from a live run; whether each committed file is an unedited
live recording is not established (see docs/eval-boundary.md). Cases without a
committed fixture are reported as "pending" and skipped (NOT failed), so the badge
stays honest while the remaining cases have no fixture file. The replayed
subset is still gated on a hard floor and a regression check vs
`autoresearch/baseline.json`.

Fails (exit 1) if:
  - fewer than --min-cases fixtures are present (the committed corpus must not shrink)
  - replayed combined weighted field score falls below --floor
  - replayed combined field score regresses more than --tolerance below baseline.json

Run:    python3 scripts/eval_offline_replay.py --floor 0.85
Update: python3 scripts/eval_offline_replay.py --write-doc
Check:  python3 scripts/eval_offline_replay.py --check   (exit 1 if the doc is stale)
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from autoresearch.eval import critical_exact, score_extraction, score_fields  # noqa: E402

DATASET = REPO / "autoresearch" / "eval_dataset_72.json"
FIXTURE_DIR = REPO / "autoresearch" / "golden_responses"
BASELINE = REPO / "autoresearch" / "baseline.json"
DOC_PATH = REPO / "docs" / "replay-results.md"

DEFAULT_FLOOR = 0.85
LOWEST_SHOWN = 3
CELL_LIMIT = 60

# Combined score of the same fixtures under the scorer used before 2026-12-23.
PREVIOUS_SCORER_SCORE = 0.9555


def _weighted(rows: list[dict]) -> float:
    tw = sum(r["weight"] for r in rows)
    return sum(r["score"] * r["weight"] for r in rows) / tw if tw else 0.0


def _field_rows(parsed: dict, expected: dict, critical_fields: list[str]) -> list[dict]:
    """One row per scored field, unexpected fields included, from the case scorer itself."""
    return [
        {
            "field": f.name,
            "critical": f.weight > 1.0,
            "score": f.score,
            "expected": expected.get(f.name),
            "predicted": parsed.get(f.name),
        }
        for f in score_fields(parsed, expected, critical_fields)
    ]


def score_fixtures() -> tuple[list[dict], list[str], int]:
    """Return (one row per replayed fixture, ids with no fixture, corpus size)."""
    dataset = json.loads(DATASET.read_text())
    rows: list[dict] = []
    pending: list[str] = []
    for case in dataset:
        fx = FIXTURE_DIR / f"{case['id']}.json"
        if not fx.exists():
            pending.append(case["id"])
            continue
        parsed = json.loads(fx.read_text()).get("parsed_extraction", {}) or {}
        rows.append(
            {
                "id": case["id"],
                "split": case["split"],
                "doc_type": case["doc_type"],
                "weight": case["weight"],
                "score": score_extraction(parsed, case["expected"], case["critical_fields"]),
                "fields": _field_rows(parsed, case["expected"], case["critical_fields"]),
                "critical_exact": critical_exact(
                    score_fields(parsed, case["expected"], case["critical_fields"])
                ),
            }
        )
    return rows, pending, len(dataset)


def build_summary(rows: list[dict], pending: list[str], corpus_cases: int, floor: float) -> dict:
    golden = [r for r in rows if r["split"] == "golden"]
    adv = [r for r in rows if r["split"] == "adversarial"]
    per_doc: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        per_doc[r["doc_type"]].append(r)
    baseline_score = (
        json.loads(BASELINE.read_text()).get("overall_score") if BASELINE.exists() else None
    )
    return {
        "corpus_cases": corpus_cases,
        "replayed": len(rows),
        "pending_fixtures": len(pending),
        "pending_ids_sample": sorted(pending)[:8],
        "field_acc_combined": round(_weighted(rows), 4),
        "field_acc_golden": round(_weighted(golden), 4),
        "field_acc_adversarial": round(_weighted(adv), 4),
        "critical_fields_exact": sum(r["critical_exact"][0] for r in rows),
        "critical_fields": sum(r["critical_exact"][1] for r in rows),
        "baseline_score": baseline_score,
        "floor": floor,
        "per_doc_type": {
            dt: {"field_acc": round(_weighted(rs), 4), "count": len(rs)}
            for dt, rs in sorted(per_doc.items())
        },
    }


def per_case(rows: list[dict]) -> list[dict]:
    """Public per-case rows, weakest first (score ascending, then id)."""
    out = [
        {
            "id": r["id"],
            "split": r["split"],
            "doc_type": r["doc_type"],
            "weight": r["weight"],
            "score": round(r["score"], 4),
        }
        for r in rows
    ]
    return sorted(out, key=lambda r: (r["score"], r["id"]))


def _doc_label() -> str:
    try:
        return DOC_PATH.relative_to(REPO).as_posix()
    except ValueError:
        return DOC_PATH.name


def _code(text: str) -> str:
    """Wrap text as a Markdown code span that is safe inside a table cell."""
    text = text.replace("|", "\\|")
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    pad = " " if longest else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _cell(value: Any) -> str:
    """Render an expected or predicted value: lists as a count, the rest as short JSON."""
    if isinstance(value, list):
        return f"list: {len(value)} {'item' if len(value) == 1 else 'items'}"
    text = json.dumps(value, sort_keys=True)
    if len(text) > CELL_LIMIT:
        text = text[:CELL_LIMIT] + "..."
    return _code(text)


def render_doc(rows: list[dict], summary: dict) -> str:
    cases = per_case(rows)
    fields_by_id = {r["id"]: r["fields"] for r in rows}
    command = f"python3 scripts/{Path(__file__).name}"
    lines = [
        "# Offline replay results",
        "",
        f"Generated by `{command} --write-doc`. Do not edit by hand;",
        "`tests/unit/test_eval_offline_replay.py` fails when this file is out of date.",
        "",
        "Scope: a regression test for the scorer, on the files in `autoresearch/golden_responses/`, scored",
        "against the expected values in `autoresearch/eval_dataset_72.json` with",
        "`autoresearch.eval.score_extraction` (critical fields count 2x, partial credit for near",
        "text matches, none for a wrong number). No model is called, so this is not a live-model grade and not a",
        "held-out estimate. What is and is not known about where the fixture files came from is in",
        "[eval-boundary.md](eval-boundary.md#fixture-provenance).",
        "",
        "## Summary",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Fixtures replayed | {summary['replayed']} of {summary['corpus_cases']} lookup cases |",
        f"| Combined weighted score | {summary['field_acc_combined']:.4f} |",
        f"| Golden split | {summary['field_acc_golden']:.4f} |",
        f"| Adversarial split | {summary['field_acc_adversarial']:.4f} |",
        f"| Critical fields exactly right, no partial credit "
        f"| {summary['critical_fields_exact']} of {summary['critical_fields']} |",
        f"| `autoresearch/baseline.json` overall_score | {summary['baseline_score']} |",
        f"| Floor (default `--floor`) | {summary['floor']} |",
        "",
        f"Until 2026-12-23 the same fixtures scored {PREVIOUS_SCORER_SCORE:.4f}. The files did not change; the",
        "scorer did: a missing or extra list row, an unexpected field, and a value where null was",
        "expected now earn nothing. The score was 0.9551 until 2026-12-24, when the answer key was",
        "corrected ([changes](evidence/2026-12-24-answer-key/README.md)): the files leave out or alter",
        "values that the documents print. It was 0.8652 until 2026-12-28, when a number that is up to",
        "1% off stopped earning credit: `receipt_01` has a subtotal one cent off.",
        "",
        "## Per document type",
        "",
        "| Document type | Fixtures | Weighted score |",
        "|---|---|---|",
    ]
    for doc_type, stats in summary["per_doc_type"].items():
        lines.append(f"| {doc_type} | {stats['count']} | {stats['field_acc']:.4f} |")
    lines += [
        "",
        "## Per case",
        "",
        "Lowest score first. Weight is the case weight used in the combined score.",
        "",
        "| Case | Document type | Split | Weight | Score |",
        "|---|---|---|---|---|",
    ]
    for c in cases:
        lines.append(
            f"| `{c['id']}` | {c['doc_type']} | {c['split']} | {c['weight']:g} | {c['score']:.4f} |"
        )
    lines += ["", "## Fields that lost credit", ""]
    lost = [
        (c["id"], f)
        for c in cases
        for f in sorted(fields_by_id[c["id"]], key=lambda f: (f["score"], f["field"]))
        if f["score"] < 1.0
    ]
    if lost:
        lines += [
            "Every field scoring below 1.0, in the case order above (a case scores below 1.0 exactly",
            "when one of its fields does). List fields show item counts only; other values are JSON,",
            f"cut at {CELL_LIMIT} characters.",
            "",
            "| Case | Field | Critical | Field score | Expected | Predicted |",
            "|---|---|---|---|---|---|",
        ]
        for case_id, f in lost:
            lines.append(
                f"| `{case_id}` | `{f['field']}` | {'yes' if f['critical'] else 'no'} "
                f"| {f['score']:.4f} | {_cell(f['expected'])} | {_cell(f['predicted'])} |"
            )
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--floor",
        type=float,
        default=DEFAULT_FLOOR,
        help="hard minimum combined weighted field score",
    )
    ap.add_argument(
        "--tolerance", type=float, default=0.03, help="max field-score drop vs baseline.json"
    )
    ap.add_argument(
        "--min-cases", type=int, default=28, help="min fixtures required (corpus must not shrink)"
    )
    ap.add_argument("--out", default="eval_artifacts/offline_replay.json")
    ap.add_argument("--write-doc", action="store_true", help="rewrite docs/replay-results.md")
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed doc is stale")
    args = ap.parse_args(argv)

    rows, pending, corpus_cases = score_fixtures()
    summary = build_summary(rows, pending, corpus_cases, args.floor)
    # The doc always shows the default floor so it does not depend on the flags of one run.
    doc = render_doc(rows, {**summary, "floor": DEFAULT_FLOOR})

    if args.check:
        if not DOC_PATH.exists() or DOC_PATH.read_text() != doc:
            print(f"STALE: {DOC_PATH.name}; rerun with --write-doc")
            return 1
        print(f"OK: {DOC_PATH.name} matches the replay")
        return 0

    cases = per_case(rows)
    out = REPO / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({**summary, "per_case": cases}, indent=2))
    if args.write_doc:
        DOC_PATH.write_text(doc)
    print(json.dumps(summary, indent=2))
    if cases:
        lowest = ", ".join(f"{c['id']} {c['score']:.4f}" for c in cases[:LOWEST_SHOWN])
        print(f"\nLowest-scoring fixtures: {lowest}. Every case: {_doc_label()}")

    combined = summary["field_acc_combined"]
    baseline_score = summary["baseline_score"]
    if len(rows) < args.min_cases:
        print(f"\nFAIL: only {len(rows)} fixtures present; corpus must keep >= {args.min_cases}")
        return 1
    if combined < args.floor:
        print(f"\nFAIL: combined field score {combined} < floor {args.floor}")
        return 1
    if baseline_score is not None and combined < baseline_score - args.tolerance:
        print(
            f"\nFAIL: combined field score {combined} regressed > {args.tolerance} below baseline {baseline_score}"
        )
        return 1

    print(
        f"\nPASS: replayed {len(rows)}/{corpus_cases} corpus cases, combined field score {combined} "
        f"(baseline {baseline_score}, floor {args.floor}); {len(pending)} cases have no fixture file"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
