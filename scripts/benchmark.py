"""Sequential live extraction benchmark. See docs/metering-runbook.md.

Wall time and observed token counts are measurements. USD is a table estimate.
A new output directory keeps live predictions separate from the CI fixtures.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _load_env() -> None:
    """Inject REPO/.env into os.environ so the run is cwd-independent.

    pydantic-settings resolves env_file relative to CWD; CI/background runners
    may start elsewhere. Does not override variables already set in the real env.
    """
    import os

    env = REPO / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        # Inject when missing OR present-but-empty (an empty exported var must
        # not shadow the real .env value); never clobber a real non-empty value.
        if k and v and not os.environ.get(k):
            os.environ[k] = v


from autoresearch.eval import score_extraction  # noqa: E402

DATASET = REPO / "autoresearch" / "eval_dataset_72.json"


def _weighted_acc(rows: list[dict]) -> float:
    tw = sum(r["weight"] for r in rows)
    return sum(r["score"] * r["weight"] for r in rows) / tw if tw else 0.0


def price_traces(traces: list[dict]) -> dict:
    """Preserve pricing inputs without storing prompts or provider errors."""
    from app.services.cost_tracker import COST_PER_1K_TOKENS, CostTracker

    calls = []
    costs = []
    tracker = CostTracker()
    for trace in traces:
        call = {
            key: trace.get(key)
            for key in (
                "model",
                "operation",
                "input_tokens",
                "output_tokens",
                "cache_read_tokens",
                "cache_creation_tokens",
                "status",
                "retries",
            )
        }
        calls.append(call)
        model = call["model"]
        rate = COST_PER_1K_TOKENS.get(model)
        if not rate or call["cache_read_tokens"] or call["cache_creation_tokens"]:
            continue
        if call["status"] == "error" or call["retries"]:
            continue
        it, ot = call["input_tokens"], call["output_tokens"]
        if it is None or ot is None:
            continue
        call["usd_per_1k"] = {key: str(value) for key, value in rate.items()}
        costs.append(tracker.compute_cost(model, it, ot, call["operation"], 0).total_cost_usd)
    return {
        "calls": calls,
        "priced_calls": len(costs),
        "estimated_cost_usd": float(sum(costs)) if calls and len(costs) == len(calls) else None,
    }


async def _run_case(case: dict, fixture_dir: Path) -> dict:
    """Run one extraction sequentially, capturing observed usage and wall time."""
    import time

    from app.services.claude_extractor import extract
    from app.services.llm_tracer import clear_in_memory_traces, get_in_memory_traces

    clear_in_memory_traces()
    t0 = time.perf_counter()
    try:
        # db=None -> traces go in-memory, active-learning few-shot is skipped
        result = await extract(case["input_text"], case["doc_type"])
        extracted = result.data or {}
        model = getattr(result, "model_used", "") or ""
        raw = getattr(result, "raw_response", "") or ""
        corrections = bool(getattr(result, "corrections_applied", False))
        reflection = bool(getattr(result, "reflection_applied", False))
        err = None if result.schema_valid else "SchemaValidationError"
    except Exception as e:  # record, never abort the sweep
        extracted, model, raw, corrections, reflection, err = (
            {},
            "",
            "",
            False,
            False,
            type(e).__name__,
        )
    wall_ms = (time.perf_counter() - t0) * 1000.0

    pricing = price_traces(get_in_memory_traces())
    score = (
        score_extraction(extracted, case["expected"], case["critical_fields"]) if not err else 0.0
    )
    straight_through = (not err) and (not corrections) and (not reflection)

    if not err:
        (fixture_dir / f"{case['id']}.json").write_text(
            json.dumps(
                {
                    "case_id": case["id"],
                    "model": model,
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "raw_response": raw,
                    "parsed_extraction": extracted,
                },
                indent=2,
            )
        )

    return {
        "id": case["id"],
        "split": case["split"],
        "doc_type": case["doc_type"],
        "weight": case["weight"],
        "score": score,
        "model": model,
        "latency_ms": round(wall_ms, 1),
        **pricing,
        "corrections_applied": corrections,
        "reflection_applied": reflection,
        "straight_through": straight_through,
        "error": err,
    }


async def main(limit: int | None, output: Path) -> None:
    fixture_dir = output / "predictions"
    output.mkdir(parents=True, exist_ok=False)
    fixture_dir.mkdir()
    _load_env()
    content = DATASET.read_bytes()
    dataset = json.loads(content)
    if limit:
        dataset = dataset[:limit]

    rows: list[dict] = []
    for i, case in enumerate(dataset, 1):
        r = await _run_case(case, fixture_dir)
        rows.append(r)
        flag = r["error"] or f"acc={r['score']:.3f} {r['latency_ms']:.0f}ms"
        print(f"[{i:>2}/{len(dataset)}] {r['id']:<28} {flag}")

    summary = summarize(rows)
    summary["timestamp"] = datetime.now(UTC).isoformat()
    summary["dataset_sha256"] = hashlib.sha256(content).hexdigest()
    report = output / "report.json"
    report.write_text(json.dumps(summary, indent=2))
    print(report)
    if summary["errors"]:
        raise SystemExit(1)


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r["error"]]
    golden = [r for r in ok if r["split"] == "golden"]
    adv = [r for r in ok if r["split"] == "adversarial"]
    lat = sorted(r["latency_ms"] for r in ok)
    per_doc: dict[str, list[dict]] = defaultdict(list)
    for r in ok:
        per_doc[r["doc_type"]].append(r)

    def _pct(vals: list[float], q: float) -> float:
        if not vals:
            return 0.0
        idx = min(len(vals) - 1, int(round(q * (len(vals) - 1))))
        return round(vals[idx], 1)

    prices = [r["estimated_cost_usd"] for r in ok if r["estimated_cost_usd"] is not None]
    return {
        "dataset": str(DATASET.relative_to(REPO)),
        "case_count": len(rows),
        "scored_ok": len(ok),
        "errors": [r["id"] for r in rows if r["error"]],
        "field_acc_all_attempts": round(_weighted_acc(rows), 4) if rows else None,
        "field_acc_combined": round(_weighted_acc(ok), 4) if ok else None,
        "field_acc_golden": round(_weighted_acc(golden), 4) if golden else None,
        "field_acc_adversarial": round(_weighted_acc(adv), 4) if adv else None,
        "n_golden": len(golden),
        "n_adversarial": len(adv),
        "latency_ms_p50": _pct(lat, 0.50) if ok else None,
        "latency_ms_p95": _pct(lat, 0.95) if ok else None,
        "priced_documents": len(prices),
        "estimated_avg_cost_per_doc_usd": statistics.mean(prices)
        if prices and len(prices) == len(ok)
        else None,
        "straight_through_rate": round(sum(r["straight_through"] for r in ok) / len(ok), 4)
        if ok
        else None,
        "per_doc_type": {
            dt: {"field_acc": round(_weighted_acc(rs), 4), "count": len(rs)}
            for dt, rs in sorted(per_doc.items())
        },
        "per_case": rows,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None, help="run only the first N cases (smoke)")
    ap.add_argument("--output-dir", type=Path, required=True, help="new directory for live results")
    args = ap.parse_args()
    if args.limit is not None and args.limit < 1:
        ap.error("--limit must be positive")
    asyncio.run(main(args.limit, args.output_dir))
