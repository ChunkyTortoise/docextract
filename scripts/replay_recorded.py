"""Replay the recorded model answers through today's extraction code. No model call, no key.

Each saved answer belongs to one exact request: model, system prompt, tools, settings and the
prompt with its document. The real client builds today's request, and only HTTP is replaced: an
answer is handed back when the hash of the request matches a recorded one. A changed prompt,
schema or model has no recorded answer, so this fails until there is a new recording.

The score is the recorded answers replayed through today's code. It is not a new model result.

    python scripts/replay_recorded.py            (exit 1 on a changed request or an old result file)
    python scripts/replay_recorded.py --write    (save the result beside the recording)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import anthropic  # noqa: E402

from app.config import Settings  # noqa: E402
from app.services import claude_extractor  # noqa: E402
from scripts import recorded_run  # noqa: E402

# The recording that today's requests must match. After a new recorded run, point this at it.
RECORDING = REPO / "docs" / "evidence" / "recorded-sonnet-5-6-iso-dates" / "full"
RESULT = RECORDING / "replayed.json"
MIN_CASES = 72  # a shorter recording must not pass as a full one
FLOOR = 0.85

# Default models of the app that no recorded run covers. Do not add to this: record a run.
NEVER_RECORDED = {"claude-sonnet-4-6", "claude-haiku-4-5-20251001"}

# The HTTP library this SDK version was built on (httpx before 1.0, httpx2 since).
http = sys.modules[anthropic.DefaultAsyncHttpxClient.__mro__[-2].__module__.split(".")[0]]


class ReplayError(Exception):
    """The recording cannot answer what today's code asks."""


def request_key(body: dict[str, Any]) -> str:
    """Hash of a whole request. Only the order of the top-level names does not count."""
    ordered = json.dumps(sorted(body.items()), ensure_ascii=False)
    return hashlib.sha256(ordered.encode()).hexdigest()


class Recording:
    """Answers requests from a saved run. Stands in for the SpendGuard of a recorded run."""

    def __init__(self, run: Path) -> None:
        self.model = recorded_run.MODEL
        self.case_id: str | None = None
        self.calls: list[dict[str, Any]] = []
        self.stopped: str | None = None
        self.recorded = 0
        self._requests: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._answers: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)
        for path in sorted((run / "raw").glob("*.json")):
            try:
                call = json.loads(path.read_text())
                if call["status"] != 200:
                    continue  # the run sent this one again, or the case has no answer
                json.loads(call["response_body"])
                key = (call["case_id"], request_key(call["request_body"]))
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ReplayError(f"{path} is not a recorded call: {exc!r}") from exc
            self._answers[key].append(call)
            self._requests[call["case_id"]].append(call["request_body"])
            self.recorded += 1

    def answer(self, request: Any) -> Any:
        body = json.loads(request.content)
        waiting = self._answers.get((str(self.case_id), request_key(body)))
        if not waiting:
            # The extractor can swallow an error, so the reason is kept here.
            self.stopped = self.stopped or self._explain(body)
            return http.Response(
                400, json={"type": "error", "error": {"type": "invalid_request_error"}}
            )
        call = waiting.popleft()
        self.calls.append(call)
        return http.Response(
            200, content=call["response_body"], headers={"content-type": "application/json"}
        )

    def _explain(self, body: dict[str, Any]) -> str:
        """Name the parts that differ from the closest recorded request of this case."""

        def changed(old: dict[str, Any]) -> list[str]:
            return sorted(
                name
                for name in old.keys() | body.keys()
                if json.dumps(old.get(name)) != json.dumps(body.get(name))
            )

        differences = [changed(old) for old in self._requests[str(self.case_id)]]
        parts = min(differences, key=len, default=[]) or ["the number of calls"]
        return f"{self.case_id}: no recorded answer for this request, changed: {', '.join(parts)}"


async def replay(run: Path = RECORDING) -> dict[str, Any]:
    """Score the recorded answers as today's code reads them, or raise ReplayError."""
    try:
        case_ids = json.loads((run / "manifest.json").read_text())["case_ids"]
        before = json.loads((run / "report.json").read_text())
    except (OSError, ValueError, KeyError) as exc:
        raise ReplayError(f"{run} is not a recorded run: {exc!r}") from exc
    if len(set(case_ids)) < MIN_CASES:
        raise ReplayError(f"{run} covers {len(set(case_ids))} cases, not {MIN_CASES}")
    dataset = {case["id"]: case for case in json.loads(recorded_run.DATASET.read_text())}
    if unknown := [case_id for case_id in case_ids if case_id not in dataset]:
        raise ReplayError(f"recorded cases that the dataset no longer has: {', '.join(unknown)}")
    recording = Recording(run)

    def client(**_kwargs: Any) -> anthropic.AsyncAnthropic:
        transport = http.MockTransport(recording.answer)
        return anthropic.AsyncAnthropic(
            api_key="replay", http_client=anthropic.DefaultAsyncHttpxClient(transport=transport)
        )

    # The defaults in the code, not this machine's .env.
    defaults = {
        name: Settings.model_fields[name].get_default(call_default_factory=True)
        for name in ("confidence_thresholds", "extraction_confidence_threshold")
    }
    rows = []
    with (
        patch.multiple(claude_extractor.settings, extraction_models=[recording.model], **defaults),
        patch.object(claude_extractor, "AsyncAnthropic", client),
    ):
        for case_id in case_ids:
            row, _ = await recorded_run._run_case(dataset[case_id], recording)  # type: ignore[arg-type]
            if recording.stopped:
                raise ReplayError(recording.stopped)
            rows.append(row)

    old_rows = {row["id"]: row for row in before["per_case"]}
    return {
        "what": "recorded answers replayed through today's code, not a new model result",
        "model_that_answered": before["model"],
        "cases": len(rows),
        "calls_recorded": recording.recorded,
        "calls_replayed": len(recording.calls),
        "recorded_score": before["field_score_all_attempts"],
        "replayed_score": round(
            sum(r["score"] * r["weight"] for r in rows) / sum(r["weight"] for r in rows), 4
        ),
        "critical_fields_exact": sum(r["critical_exact"] for r in rows),
        "critical_fields": sum(r["critical_total"] for r in rows),
        "changed_cases": [
            {
                "id": row["id"],
                "recorded": {k: old_rows[row["id"]][k] for k in ("score", "error")},
                "replayed": {k: row[k] for k in ("score", "error")},
            }
            for row in rows
            if abs(row["score"] - old_rows[row["id"]]["score"]) > 1e-9
            or row["error"] != old_rows[row["id"]]["error"]
        ],
    }


def unmeasured_defaults() -> list[str]:
    """Default extraction models that have no recorded run and are not a known gap."""
    defaults = Settings.model_fields["extraction_models"].default
    return [m for m in defaults if m not in NEVER_RECORDED | {recorded_run.MODEL}]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help=f"save {RESULT.name}")
    args = parser.parse_args(argv)
    if models := unmeasured_defaults():
        print(f"FAIL: default extraction model without a recorded run: {', '.join(models)}")
        return 1
    try:
        result = asyncio.run(replay())
    except ReplayError as exc:
        print(f"FAIL: {exc}")
        print("A changed request needs a new recorded run: docs/runbooks/recorded-run.md")
        return 1
    text = json.dumps(result, indent=2) + "\n"
    print(text, end="")
    if result["replayed_score"] < FLOOR:
        print(f"FAIL: {result['replayed_score']} is below the floor {FLOOR}")
        return 1
    if args.write:
        RESULT.write_text(text)
    elif not RESULT.exists() or RESULT.read_text() != text:
        print(f"FAIL: {RESULT.name} is out of date, run again with --write")
        return 1
    print(
        f"PASS: {result['cases']} recorded cases replayed through today's code score "
        f"{result['replayed_score']} (recorded run: {result['recorded_score']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
