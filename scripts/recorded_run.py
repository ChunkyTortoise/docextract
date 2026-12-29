"""One recorded run of the 72 lookup cases on one model, under a hard spend cap.

Paid. Read docs/runbooks/recorded-run.md first. Every request and raw response is saved with its
request id, and failed cases stay in the results.

    python scripts/recorded_run.py --limit 3 --output-dir RUN/smoke --ledger RUN/ledger.json
    python scripts/recorded_run.py --output-dir RUN/full --ledger RUN/ledger.json
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import math
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.config import settings  # noqa: E402
from app.schemas.document_types import DOCUMENT_TYPE_MAP  # noqa: E402
from app.services import claude_extractor  # noqa: E402
from app.services.cost_tracker import COST_PER_1K_TOKENS  # noqa: E402
from app.services.model_router import reset_shared_routers  # noqa: E402
from app.services.prompt_config import prompt_fingerprint  # noqa: E402
from autoresearch.eval import critical_exact, score_extraction, score_fields  # noqa: E402
from scripts.spend_guard import SpendGuard  # noqa: E402

DATASET = REPO / "autoresearch" / "eval_dataset_72.json"
MODEL = "claude-sonnet-5-6"
APPROVED_MAX_USD = Decimal("5")  # one run, smoke run and retries included


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(REPO), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    return {
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
    }


def answer_key_problems(cases: list[dict[str, Any]]) -> list[str]:
    """Cases whose own expected answer, returned through the schema, scores below 1.0.

    The model can only answer in the fields of the schema, so such a case would measure the
    answer key and not the model.
    """
    problems = []
    for case in cases:
        schema = DOCUMENT_TYPE_MAP.get(case["doc_type"])
        if schema is None:
            problems.append(f"{case['id']}: no schema for {case['doc_type']!r}")
            continue
        try:
            answer = schema.model_validate(case["expected"]).model_dump()
        except ValidationError as exc:
            problems.append(f"{case['id']}: {exc.error_count()} values the schema rejects")
            continue
        score = score_extraction(answer, case["expected"], case["critical_fields"])
        if not math.isclose(score, 1.0):
            problems.append(f"{case['id']}: a perfect answer scores {score:.4f}")
    return problems


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


async def _run_case(case: dict[str, Any], guard: SpendGuard) -> tuple[dict[str, Any], dict]:
    """One attempt at one case. Errors become a scored zero, never an exception."""
    reset_shared_routers()  # an earlier failure must not skip this case
    guard.case_id = case["id"]
    first_call = len(guard.calls)
    started = time.perf_counter()
    data: dict[str, Any] = {}
    result = None
    error = None
    try:
        result = await claude_extractor.extract(case["input_text"], case["doc_type"])
        data = result.data or {}
        if not result.schema_valid:
            error = "SchemaValidationError"
    except Exception as exc:
        error = type(exc).__name__
    # The correction pass swallows a refused call, so ask the guard, not the result.
    if guard.stopped:
        error = "RunStopped"
    calls = guard.calls[first_call:]
    exact, critical = critical_exact(
        score_fields({} if error else data, case["expected"], case["critical_fields"])
    )
    row = {
        "id": case["id"],
        "split": case["split"],
        "doc_type": case["doc_type"],
        "weight": case["weight"],
        "error": error,
        "score": 0.0
        if error
        else score_extraction(data, case["expected"], case["critical_fields"]),
        "critical_exact": 0 if error else exact,
        "critical_total": critical,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "corrections_applied": bool(result and result.corrections_applied),
        "calls": len(calls),
        "raw_files": [f"raw/{c['call']:04d}.json" for c in calls],
        "request_ids": [c["request_id"] for c in calls if c["request_id"]],
        "measured_usd": float(sum(Decimal(c["measured_usd"] or 0) for c in calls)),
    }
    prediction = {
        "case_id": case["id"],
        "model": guard.model,
        "recorded_at": datetime.now(UTC).isoformat(),
        "error": error,
        "request_ids": row["request_ids"],
        "raw_files": row["raw_files"],
        "parsed_extraction": data,
    }
    return row, prediction


def summarize(rows: list[dict[str, Any]], cases: list[dict], guard: SpendGuard) -> dict[str, Any]:
    done = sorted(r["latency_ms"] for r in rows if not r["error"])
    weight = sum(r["weight"] for r in rows)

    def percentile(q: float) -> float | None:
        return done[round(q * (len(done) - 1))] if done else None

    return {
        "model": guard.model,
        "finished_at": datetime.now(UTC).isoformat(),
        "stopped": guard.stopped,
        "case_count": len(rows),
        "not_run": [c["id"] for c in cases[len(rows) :]],
        "errors": {r["id"]: r["error"] for r in rows if r["error"]},
        # Errors count as zero, so a failed case can only lower this.
        "field_score_all_attempts": round(sum(r["score"] * r["weight"] for r in rows) / weight, 4)
        if weight
        else None,
        "critical_fields_exact": sum(r["critical_exact"] for r in rows),
        "critical_fields": sum(r["critical_total"] for r in rows),
        "latency_ms_p50": percentile(0.50),
        "latency_ms_p95": percentile(0.95),
        "calls": len(guard.calls),
        "calls_without_usage": sum(c["measured_usd"] is None for c in guard.calls),
        "measured_usd": float(sum(Decimal(c["measured_usd"] or 0) for c in guard.calls)),
        "counted_usd_all_runs": float(guard.counted),
        "max_usd": str(guard.max_usd),
        "per_case": rows,
    }


async def run(
    *,
    output: Path,
    ledger: Path,
    max_usd: Decimal = APPROVED_MAX_USD,
    limit: int | None = None,
    transport: Any = None,
) -> int:
    """Return 0 when every case succeeded, 1 with failed cases, 3 when the guard stopped it."""
    state = git_state()
    if state["dirty"]:
        raise ValueError("uncommitted changes: commit first, so the manifest names the real code")
    if not settings.anthropic_api_key:
        raise ValueError("ANTHROPIC_API_KEY is not set")
    content = DATASET.read_bytes()
    cases = json.loads(content)
    # Every case, also for a smoke run: it spends from the budget of the full run.
    if problems := answer_key_problems(cases):
        raise ValueError(
            f"answer key: {len(problems)} of {len(cases)} cases cannot score 1.0, "
            f"starting with {'; '.join(problems[:3])}"
        )
    cases = cases[:limit]
    ledger.parent.mkdir(parents=True, exist_ok=True)

    with ledger.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # two runs must not share one budget
        guard = SpendGuard(MODEL, max_usd, ledger, output / "raw")
        (output / "raw").mkdir(parents=True, exist_ok=False)
        (output / "predictions").mkdir()
        prices = COST_PER_1K_TOKENS.get(MODEL, {})
        _write(
            output / "manifest.json",
            {
                "started_at": datetime.now(UTC).isoformat(),
                "commit": state["commit"],
                "model": MODEL,
                "max_usd": str(max_usd),
                "counted_usd_before": str(guard.counted),
                "case_ids": [c["id"] for c in cases],
                "dataset": str(DATASET.relative_to(REPO)),
                "dataset_sha256": hashlib.sha256(content).hexdigest(),
                "prompt_fingerprint": prompt_fingerprint(),
                "usd_per_1k_tokens": {name: str(price) for name, price in prices.items()},
                "confidence_thresholds": settings.confidence_thresholds,
                "confidence_threshold_default": settings.extraction_confidence_threshold,
                "packages": {name: version(name) for name in ("anthropic", "instructor")},
            },
        )

        def metered_client(**kwargs: Any) -> AsyncAnthropic:
            extra = {"transport": transport} if transport else {}
            http_client = DefaultAsyncHttpxClient(event_hooks=guard.hooks, **extra)
            return AsyncAnthropic(http_client=http_client, **kwargs)

        models, client_class = settings.extraction_models, claude_extractor.AsyncAnthropic
        settings.extraction_models = [MODEL]  # no fallback, or the results would mix models
        claude_extractor.AsyncAnthropic = metered_client  # type: ignore[assignment,misc]
        rows: list[dict[str, Any]] = []
        try:
            for case in cases:
                row, prediction = await _run_case(case, guard)
                rows.append(row)
                _write(output / "predictions" / f"{case['id']}.json", prediction)
                _write(output / "report.json", summarize(rows, cases, guard))
                print(f"[{len(rows):>2}/{len(cases)}] {case['id']:<28} {row['error'] or 'ok'}")
                if guard.stopped:
                    break
        finally:
            settings.extraction_models = models
            claude_extractor.AsyncAnthropic = client_class  # type: ignore[misc]

    print(f"counted against the cap: {guard.counted:.4f} of {max_usd} USD")
    if guard.stopped:
        print(f"STOPPED: {guard.stopped}")
        return 3
    return 1 if any(r["error"] for r in rows) else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory")
    parser.add_argument("--ledger", type=Path, required=True, help="same file for every run")
    parser.add_argument("--max-usd", type=Decimal, default=APPROVED_MAX_USD)
    parser.add_argument("--limit", type=int, help="only the first N cases")
    args = parser.parse_args(argv)
    if not 0 < args.max_usd <= APPROVED_MAX_USD:
        parser.error(f"--max-usd must be above 0 and at most {APPROVED_MAX_USD}, the approved cap")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    return args


if __name__ == "__main__":
    options = parse_args()
    raise SystemExit(
        asyncio.run(
            run(
                output=options.output_dir,
                ledger=options.ledger,
                max_usd=options.max_usd,
                limit=options.limit,
            )
        )
    )
