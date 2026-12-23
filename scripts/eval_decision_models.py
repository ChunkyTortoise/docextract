#!/usr/bin/env python3
"""
Compare decision models with the production Claude classifier on document type.

Providers: Gemini Decision 2, SubQ Snap 1.3 and Claude Haiku 4.5 (the first model in
settings.classification_models, called with the production prompt and tool).

Dry run by default: prints the plan and a cost estimate, and makes no API call.

Usage:
  python scripts/eval_decision_models.py
  python scripts/eval_decision_models.py --live --slices out_of_scope
  python scripts/eval_decision_models.py --live --confirm-synthetic

--confirm-synthetic states that no golden or adversarial case holds a real document.
Free API tiers may use submitted text for training and human review, so the script
refuses to send those slices without it.

How it scores:
  - Every provider gets the same truncated text and the same option descriptions.
  - A failed call is an error, never an "unknown" prediction. Errors count as wrong
    in accuracy and are left out of calibration and accept/reject rates.
  - Latency is the wall time of the final HTTP attempt, measured from this machine.
  - Cost is measured tokens times the list prices below. Check them before publishing.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import math
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from app.services.classifier import CLASSIFY_TOOL, DOCUMENT_TYPES  # noqa: E402
from app.services.prompt_config import config as prompt_config  # noqa: E402
from app.services.prompt_config import prompt_fingerprint  # noqa: E402

SLICE_PATHS = {
    "golden": REPO_ROOT / "evals" / "golden_set.jsonl",
    "adversarial": REPO_ROOT / "evals" / "adversarial_set.jsonl",
    "out_of_scope": REPO_ROOT / "evals" / "out_of_scope_set.jsonl",
}
# This slice is authored as synthetic, so it needs no --confirm-synthetic.
KNOWN_SYNTHETIC = {"out_of_scope"}

# Blank documents. The corpus labels them for extraction; a classifier should say unknown.
LABEL_OVERRIDES = {"doc_empty": "unknown", "adv_blank_page": "unknown"}

# Same wording as the production classify prompt (a test enforces this).
OPTIONS = {
    "invoice": "A bill from a vendor requesting payment",
    "purchase_order": "A buyer's order requesting goods/services",
    "receipt": "Proof of purchase/payment",
    "bank_statement": "Bank account transaction history",
    "identity_document": "Passport, driver's license, national ID",
    "medical_record": "Patient health record, visit notes, prescriptions",
    "unknown": "Cannot determine type",
}
QUESTION_KEY = "document_type"
QUESTION = {
    QUESTION_KEY: {
        "type": "choice",
        "instructions": "Which type of document is this?",
        "criteria": OPTIONS,
    }
}

MAX_ATTEMPTS = 3
TIMEOUT_SECONDS = 60.0
THRESHOLDS = [0.5, 0.6, 0.7, 0.8, 0.9, 0.95]


@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    url: str
    env_key: str
    usd_per_m_input: float
    usd_per_m_output: float
    build_headers: Callable[[str], dict[str, str]]
    build_body: Callable[[str], dict[str, Any]]
    parse: Callable[[dict[str, Any]], tuple[str, float, int, int]]


def _clip(text: str) -> str:
    return text[: prompt_config.params.classify_text_limit]


def _decision_input(text: str) -> str:
    # The prefix keeps the input non-empty for blank documents.
    return f"Document text:\n{_clip(text)}"


def _parse_choice(data: dict[str, Any]) -> tuple[str, float]:
    answer = data["answers"][QUESTION_KEY]
    choice = answer["choice"]
    # The winning option's probability, so both decision models use one definition.
    return choice, float(answer["probabilities"][choice])


def _parse_gemini(data: dict[str, Any]) -> tuple[str, float, int, int]:
    usage = data["usage"]
    return *_parse_choice(data), usage["total_input_tokens"], usage["total_output_tokens"]


def _parse_subq(data: dict[str, Any]) -> tuple[str, float, int, int]:
    usage = data["usage"]
    return *_parse_choice(data), usage["input_tokens"], usage["output_tokens"]


def _parse_claude(data: dict[str, Any]) -> tuple[str, float, int, int]:
    for block in data["content"]:
        if block.get("type") == "tool_use" and block.get("name") == CLASSIFY_TOOL["name"]:
            result, usage = block["input"], data["usage"]
            return (
                result["document_type"],
                float(result["confidence"]),
                usage["input_tokens"],
                usage["output_tokens"],
            )
    raise ValueError("no classify_document tool call in reply")


CLAUDE_MODEL = "claude-haiku-4-5-20251001"

PROVIDERS = {
    "gemini": Provider(
        name="gemini",
        model="gemini-decision-2",
        url="https://generativelanguage.googleapis.com/v1beta/decisions",
        env_key="GEMINI_API_KEY",
        usd_per_m_input=0.10,
        usd_per_m_output=0.0,
        build_headers=lambda key: {"x-goog-api-key": key},
        build_body=lambda text: {
            "model": "gemini-decision-2",
            "input": _decision_input(text),
            "questions": QUESTION,
        },
        parse=_parse_gemini,
    ),
    "subq": Provider(
        name="subq",
        model="subq-snap-1.3",
        url="https://api.subq.ai/v1/systemone",
        env_key="SUBQ_API_KEY",
        usd_per_m_input=0.04,  # list price; $0.02 while the discount runs to 2026-12-27
        usd_per_m_output=0.0,
        build_headers=lambda key: {"authorization": f"Bearer {key}"},
        build_body=lambda text: {
            "model": "subq-snap-1.3",
            "state": _decision_input(text),
            "questions": QUESTION,
            "store": False,
        },
        parse=_parse_subq,
    ),
    "claude": Provider(
        name="claude",
        model=CLAUDE_MODEL,
        url="https://api.anthropic.com/v1/messages",
        env_key="ANTHROPIC_API_KEY",
        usd_per_m_input=1.00,
        usd_per_m_output=5.00,
        build_headers=lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
        build_body=lambda text: {
            "model": CLAUDE_MODEL,
            "max_tokens": 256,
            "messages": [
                {"role": "user", "content": prompt_config.classify_prompt.format(text=_clip(text))}
            ],
            "tools": [CLASSIFY_TOOL],
            "tool_choice": {"type": "tool", "name": CLASSIFY_TOOL["name"]},
        },
        parse=_parse_claude,
    ),
}


def load_cases(paths: dict[str, Path] | None = None) -> list[dict[str, Any]]:
    cases = []
    for slice_name, path in (paths or SLICE_PATHS).items():
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            if "_meta" in raw or raw.get("retired"):
                continue
            cases.append(
                {
                    "id": raw["id"],
                    "slice": slice_name,
                    "label": LABEL_OVERRIDES.get(raw["id"], raw["doc_type"]),
                    "input_text": raw["input_text"],
                }
            )
    return cases


def _retry_delay(response: httpx.Response | None, attempt: int) -> float:
    if response is not None:
        try:
            delay = float(response.headers["retry-after"])
        except (KeyError, ValueError):
            delay = -1.0
        if math.isfinite(delay) and delay >= 0:
            return min(delay, 60.0)
    return float(2**attempt)


def call_case(
    client: httpx.Client,
    provider: Provider,
    case: dict[str, Any],
    env: dict[str, str],
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Classify one case. Never raises on API failure; the row carries the error."""
    row: dict[str, Any] = {
        "id": case["id"],
        "slice": case["slice"],
        "label": case["label"],
        "predicted": None,
        "confidence": None,
        "latency_ms": None,
        "input_tokens": 0,
        "output_tokens": 0,
        "attempts": 0,
        "error": None,
    }
    headers = provider.build_headers(env[provider.env_key])
    body = provider.build_body(case["input_text"])
    for attempt in range(1, MAX_ATTEMPTS + 1):
        row["attempts"] = attempt
        response = None
        started = time.perf_counter()
        try:
            response = client.post(
                provider.url, headers=headers, json=body, timeout=TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            row["error"] = type(exc).__name__
        else:
            row["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
            if response.status_code == 200:
                break
            # The status only: error bodies can echo keys or document text.
            row["error"] = f"HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                return row
        if attempt == MAX_ATTEMPTS:
            return row
        sleep(_retry_delay(response, attempt))

    try:
        predicted, confidence, tokens_in, tokens_out = provider.parse(response.json())
        tokens_in, tokens_out = int(tokens_in), int(tokens_out)
    except (KeyError, TypeError, ValueError) as exc:
        row["error"] = f"unusable reply: {type(exc).__name__}"
        return row
    row["input_tokens"], row["output_tokens"] = tokens_in, tokens_out
    if predicted not in DOCUMENT_TYPES or not 0.0 <= confidence <= 1.0:
        row["error"] = "unusable reply: value out of range"
        return row
    row.update(predicted=predicted, confidence=confidence, error=None)
    return row


def _answered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["error"] is None]


def _ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ranked = sorted(values)
    return ranked[min(len(ranked) - 1, round(pct * (len(ranked) - 1)))]


def score_at_threshold(rows: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    """Apply the production rule: below the threshold, the answer becomes unknown."""

    def final(row: dict[str, Any]) -> str:
        return row["predicted"] if row["confidence"] >= threshold else "unknown"

    answered = _answered(rows)
    out_of_scope = [r for r in answered if r["label"] == "unknown"]
    in_scope = [r for r in answered if r["label"] != "unknown"]
    return {
        "threshold": threshold,
        "accuracy": _ratio(sum(final(r) == r["label"] for r in answered), len(rows)),
        "false_accept_rate": _ratio(
            sum(final(r) != "unknown" for r in out_of_scope), len(out_of_scope)
        ),
        "false_reject_rate": _ratio(sum(final(r) == "unknown" for r in in_scope), len(in_scope)),
    }


def brier(rows: list[dict[str, Any]]) -> float | None:
    """Mean squared gap between top-choice confidence and whether it was right."""
    answered = _answered(rows)
    if not answered:
        return None
    gaps = [(r["confidence"] - (r["predicted"] == r["label"])) ** 2 for r in answered]
    return round(sum(gaps) / len(gaps), 4)


def expected_calibration_error(rows: list[dict[str, Any]], bins: int = 10) -> float | None:
    answered = _answered(rows)
    if not answered:
        return None
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in answered:
        grouped.setdefault(min(int(row["confidence"] * bins), bins - 1), []).append(row)
    total = sum(
        abs(sum(r["confidence"] for r in g) - sum(r["predicted"] == r["label"] for r in g))
        for g in grouped.values()
    )
    return round(total / len(answered), 4)


def summarize(rows: list[dict[str, Any]], provider_name: str) -> dict[str, Any]:
    provider = PROVIDERS[provider_name]
    answered = _answered(rows)
    latencies = [r["latency_ms"] for r in answered]
    cost = (
        sum(r["input_tokens"] for r in rows) * provider.usd_per_m_input
        + sum(r["output_tokens"] for r in rows) * provider.usd_per_m_output
    ) / 1_000_000
    return {
        "model": provider.model,
        "cases": len(rows),
        "errors": len(rows) - len(answered),
        "accuracy": _ratio(sum(r["predicted"] == r["label"] for r in answered), len(rows)),
        "accuracy_by_slice": {
            name: _ratio(
                sum(r["predicted"] == r["label"] for r in answered if r["slice"] == name),
                sum(r["slice"] == name for r in rows),
            )
            for name in sorted({r["slice"] for r in rows})
        },
        "brier": brier(rows),
        "ece": expected_calibration_error(rows),
        "at_threshold": score_at_threshold(
            rows, prompt_config.params.classification_confidence_threshold
        ),
        "threshold_sweep": [score_at_threshold(rows, t) for t in THRESHOLDS],
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95)},
        "cost_usd": round(cost, 6),
        "cost_per_1k_docs_usd": round(cost / len(answered) * 1000, 4) if answered else None,
    }


def estimate_cost(cases: list[dict[str, Any]], provider: Provider) -> float:
    """Rough planning figure: 4 characters per token, 100 output tokens for Claude."""
    chars = sum(len(json.dumps(provider.build_body(c["input_text"]))) for c in cases)
    tokens_out = 100 * len(cases)
    return (
        chars / 4 * provider.usd_per_m_input + tokens_out * provider.usd_per_m_output
    ) / 1_000_000


def _print_summary(summaries: dict[str, dict[str, Any]]) -> None:
    print(
        f"{'provider':<9}{'accuracy':>9}{'ece':>8}{'f.accept':>10}{'f.reject':>10}"
        f"{'p50 ms':>9}{'errors':>8}{'$/1k docs':>11}"
    )
    for name, s in summaries.items():
        at = s["at_threshold"]
        cells = [
            (s["accuracy"], 9),
            (s["ece"], 8),
            (at["false_accept_rate"], 10),
            (at["false_reject_rate"], 10),
            (s["latency_ms"]["p50"], 9),
            (s["errors"], 8),
            (s["cost_per_1k_docs_usd"], 11),
        ]
        print(f"{name:<9}" + "".join(f"{'n/a' if v is None else v:>{w}}" for v, w in cells))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare decision models on document type")
    parser.add_argument("--providers", nargs="+", choices=sorted(PROVIDERS), default=None)
    parser.add_argument("--slices", nargs="+", choices=sorted(SLICE_PATHS), default=None)
    parser.add_argument("--limit", type=int, default=None, help="first N cases of each slice")
    parser.add_argument("--live", action="store_true", help="make paid API calls")
    parser.add_argument(
        "--confirm-synthetic",
        action="store_true",
        help="state that no golden or adversarial case holds a real document",
    )
    parser.add_argument(
        "--out", type=Path, default=REPO_ROOT / "eval_artifacts" / "decision_models.json"
    )
    args = parser.parse_args(argv)

    slices = args.slices or list(SLICE_PATHS)
    names = sorted(args.providers or PROVIDERS)
    cases = []
    for name in slices:
        cases += load_cases({name: SLICE_PATHS[name]})[: args.limit]

    print(f"{len(cases)} cases from {', '.join(slices)}")
    for name in names:
        estimate = estimate_cost(cases, PROVIDERS[name])
        print(f"  {name:<8}{PROVIDERS[name].model:<28} estimated ${estimate:.4f}")

    if not args.live:
        print("DRY RUN: no API call made. Add --live to run.")
        return 0

    unconfirmed = sorted(set(slices) - KNOWN_SYNTHETIC)
    if unconfirmed and not args.confirm_synthetic:
        print(
            f"Refusing to send {', '.join(unconfirmed)}: check that no case holds a real "
            "document, then add --confirm-synthetic.",
            file=sys.stderr,
        )
        return 2

    skipped = [n for n in names if not os.environ.get(PROVIDERS[n].env_key)]
    active = [n for n in names if n not in skipped]
    for name in skipped:
        print(f"Skipping {name}: {PROVIDERS[name].env_key} is not set", file=sys.stderr)
    if not active:
        return 2

    env = {PROVIDERS[n].env_key: os.environ[PROVIDERS[n].env_key] for n in active}
    rows: dict[str, list[dict[str, Any]]] = {n: [] for n in active}
    complete = interrupted = False
    try:
        with httpx.Client() as client:
            # Interleaved, so a slow network spell hits every provider.
            for case in cases:
                for name in active:
                    rows[name].append(call_case(client, PROVIDERS[name], case, env))
        complete = True
    except KeyboardInterrupt:
        interrupted = True
    finally:
        # Written on every exit path: the finished calls are already paid for.
        summaries = {n: summarize(rows[n], n) for n in active}
        report = {
            "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            "complete": complete,
            "prompt_fingerprint": prompt_fingerprint(),
            "corpus_sha256": {
                n: hashlib.sha256(SLICE_PATHS[n].read_bytes()).hexdigest()[:12] for n in slices
            },
            "label_overrides": LABEL_OVERRIDES,
            "limit": args.limit,
            "providers": summaries,
            "skipped": skipped,
            "rows": rows,
        }
        # A partial report goes to its own file, so it never replaces an earlier full one.
        out_path = args.out if complete else args.out.with_suffix(".partial.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n")
    _print_summary(summaries)
    print(f"Wrote {out_path}")
    if interrupted:
        print("Stopped early: the report covers finished calls only.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
