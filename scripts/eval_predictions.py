#!/usr/bin/env python3
"""Extractor predictions for the model-graded eval jobs (Ragas and LLM-judge).

Before this module existed, `eval_ragas.py` and `eval_llm_judge.py` graded the golden
set's own `expected_output`, so they scored the reference answers instead of the
extractor. They now take a predictions artifact produced by the extractor and grade that.

Artifact shape (JSON):
  {
    "schema_version": 1,
    "generated_at": "...",
    "source_revision": "<git sha>",
    "prompt_version": "<sha256 prefix of autoresearch/prompts.yaml, or builtin-defaults>",
    "model": "<model that produced the predictions>",
    "predictions": {"<case id>": {"data": {...}, "error": null}, ...}
  }

Commands:
  generate  run the extractor over a JSONL set (PAID, needs ANTHROPIC_API_KEY)
  check     deterministic agreement of the predictions with expected_output, no model call;
            exits 1 when the mean weighted field accuracy is below --floor

Usage:
  python scripts/eval_predictions.py generate --golden evals/golden_set.jsonl --adv \
      --out eval_artifacts/predictions.json
  python scripts/eval_predictions.py check --predictions eval_artifacts/predictions.json \
      --golden evals/golden_set.jsonl --floor 0.80
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from autoresearch.eval import score_extraction  # noqa: E402

SCHEMA_VERSION = 1
PROMPTS_YAML = REPO_ROOT / "autoresearch" / "prompts.yaml"

ExtractFn = Callable[[str, str], Awaitable[tuple[dict[str, Any], str]]]


class PredictionError(ValueError):
    """The predictions artifact is missing, malformed or does not cover the cases."""


def load_jsonl(path: Path) -> list[dict]:
    cases = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        if "_meta" in parsed:
            continue
        cases.append(parsed)
    return cases


def source_revision() -> str:
    """Git revision of the code that produced the predictions."""
    env_sha = os.environ.get("GITHUB_SHA")
    if env_sha:
        return env_sha
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def prompt_version(path: Path = PROMPTS_YAML) -> str:
    """Short content hash of the runtime prompt file; names the built-in defaults otherwise."""
    if not path.exists():
        return "builtin-defaults"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def critical_fields(case: dict) -> list[str]:
    """Critical field names from a `critical:a,b,c` tag in the case."""
    for tag in case.get("tags", []):
        if tag.startswith("critical:"):
            return [f for f in tag.removeprefix("critical:").split(",") if f]
    return []


def build_artifact(
    predictions: dict[str, dict[str, Any]],
    *,
    model: str,
    revision: str,
    prompt_ver: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "source_revision": revision,
        "prompt_version": prompt_ver,
        "model": model,
        "predictions": predictions,
    }


async def generate(
    cases: list[dict],
    extract_fn: ExtractFn,
    concurrency: int = 3,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Run `extract_fn(input_text, doc_type) -> (data, model)` over every case.

    A failed extraction is recorded (empty data plus the error) rather than aborting, so
    the downstream graders see the failure instead of a missing case.
    """
    sem = asyncio.Semaphore(concurrency)
    models: set[str] = set()

    async def _one(case: dict) -> tuple[str, dict[str, Any]]:
        async with sem:
            try:
                data, model = await extract_fn(case["input_text"], case["doc_type"])
                if model:
                    models.add(model)
                return case["id"], {"data": data or {}, "error": None}
            except Exception as exc:  # recorded, never silently dropped
                return case["id"], {"data": {}, "error": f"{type(exc).__name__}: {exc}"}

    pairs = await asyncio.gather(*[_one(c) for c in cases])
    return dict(pairs), ",".join(sorted(models)) or "unknown"


def load_predictions(
    path: Path,
    cases: list[dict],
    *,
    expect_revision: str | None = None,
    expect_prompt_version: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Load and validate a predictions artifact against the cases that will be graded.

    When *expect_revision* / *expect_prompt_version* are given, the artifact must have
    been produced by that code revision and prompt file, so stale predictions cannot be
    graded as if they came from the current checkout.
    """
    if not path.exists():
        raise PredictionError(f"predictions artifact not found: {path}")
    try:
        artifact = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise PredictionError(f"predictions artifact is not valid JSON: {exc}") from exc
    if not isinstance(artifact, dict) or artifact.get("schema_version") != SCHEMA_VERSION:
        raise PredictionError(f"unsupported predictions schema in {path}")
    for key in ("source_revision", "prompt_version", "model"):
        if not artifact.get(key):
            raise PredictionError(f"predictions artifact lacks {key!r}")
    if expect_revision and artifact["source_revision"] != expect_revision:
        raise PredictionError(
            f"predictions come from revision {artifact['source_revision']!r}, "
            f"expected {expect_revision!r}"
        )
    if expect_prompt_version and artifact["prompt_version"] != expect_prompt_version:
        raise PredictionError(
            f"predictions used prompt_version {artifact['prompt_version']!r}, "
            f"expected {expect_prompt_version!r}"
        )
    preds = artifact.get("predictions")
    if not isinstance(preds, dict):
        raise PredictionError("predictions artifact lacks a 'predictions' object")
    missing = [c["id"] for c in cases if c["id"] not in preds]
    if missing:
        raise PredictionError(
            f"{len(missing)} case(s) have no prediction, e.g. {', '.join(missing[:5])}"
        )
    for case in cases:
        entry = preds[case["id"]]
        if not isinstance(entry, dict) or not isinstance(entry.get("data"), dict):
            raise PredictionError(f"prediction for {case['id']!r} lacks a 'data' object")
    return preds


def attach_predictions(cases: list[dict], preds: dict[str, dict[str, Any]]) -> list[dict]:
    """Return copies of the cases carrying the extractor output under `prediction`."""
    return [{**c, "prediction": preds[c["id"]]["data"]} for c in cases]


def output_under_test(case: dict) -> dict:
    """The extraction a grader should score. Never falls back to the reference answer."""
    if "prediction" not in case:
        raise PredictionError(
            f"case {case.get('id')!r} has no prediction; pass --predictions "
            "(grading expected_output would score the reference answer, not the extractor)"
        )
    return case["prediction"]


def agreement(case: dict) -> float | None:
    """Weighted field accuracy of the prediction against expected_output (no model call)."""
    expected = case.get("expected_output")
    if not isinstance(expected, dict):
        return None
    return score_extraction(output_under_test(case), expected, critical_fields(case))


def failing_cases(cases: list[dict], case_floor: float) -> list[tuple[str, float]]:
    """(id, score) for every scored case below *case_floor*; the mean can hide these."""
    out = []
    for case in cases:
        score = agreement(case)
        if score is not None and score < case_floor:
            out.append((str(case.get("id")), score))
    return out


def mean_agreement(cases: list[dict]) -> tuple[float, int]:
    scores = [s for s in (agreement(c) for c in cases) if s is not None]
    return (sum(scores) / len(scores) if scores else 0.0), len(scores)


async def _live_extract(text: str, doc_type: str) -> tuple[dict[str, Any], str]:
    from app.services.claude_extractor import extract

    result = (await extract(text, doc_type)).require_valid()
    return (result.data or {}), (getattr(result, "model_used", "") or "")


def _load_cases(golden: Path, adv: bool) -> list[dict]:
    cases = load_jsonl(golden)
    if adv:
        adv_path = golden.parent / "adversarial_set.jsonl"
        if adv_path.exists():
            cases.extend(load_jsonl(adv_path))
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="run the extractor over a case set (paid)")
    g.add_argument("--golden", type=Path, default=REPO_ROOT / "evals" / "golden_set.jsonl")
    g.add_argument("--adv", action="store_true")
    g.add_argument("--out", type=Path, default=REPO_ROOT / "eval_artifacts" / "predictions.json")
    g.add_argument("--concurrency", type=int, default=3)

    c = sub.add_parser("check", help="deterministic agreement with expected_output")
    c.add_argument("--golden", type=Path, default=REPO_ROOT / "evals" / "golden_set.jsonl")
    c.add_argument("--adv", action="store_true")
    c.add_argument(
        "--predictions", type=Path, default=REPO_ROOT / "eval_artifacts" / "predictions.json"
    )
    c.add_argument("--floor", type=float, default=0.80)
    c.add_argument(
        "--case-floor",
        type=float,
        default=0.5,
        help="also fail when any single case scores below this (the mean can hide a wrong case)",
    )
    c.add_argument(
        "--ignore-provenance",
        action="store_true",
        help="skip the source_revision / prompt_version match against this checkout",
    )

    args = parser.parse_args()
    cases = _load_cases(args.golden, args.adv)

    if args.cmd == "generate":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ERROR: ANTHROPIC_API_KEY is not set (this command makes paid calls)")
            sys.exit(1)
        preds, model = asyncio.run(generate(cases, _live_extract, args.concurrency))
        artifact = build_artifact(
            preds, model=model, revision=source_revision(), prompt_ver=prompt_version()
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(artifact, indent=2))
        errors = sum(1 for p in preds.values() if p["error"])
        print(f"Wrote {len(preds)} predictions ({errors} extraction errors) to {args.out}")
        return

    try:
        preds = load_predictions(
            args.predictions,
            cases,
            expect_revision=None if args.ignore_provenance else source_revision(),
            expect_prompt_version=None if args.ignore_provenance else prompt_version(),
        )
    except PredictionError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
    attached = attach_predictions(cases, preds)
    mean, n = mean_agreement(attached)
    print(f"mean weighted field accuracy {mean:.4f} over {n} cases (floor {args.floor})")
    if n == 0 or mean < args.floor:
        print("FAIL: predictions disagree with expected_output below the floor", file=sys.stderr)
        sys.exit(1)
    bad = failing_cases(attached, args.case_floor)
    if bad:
        shown = ", ".join(f"{cid}={score:.2f}" for cid, score in bad[:10])
        print(
            f"FAIL: {len(bad)} case(s) below the per-case floor {args.case_floor}: {shown}",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
