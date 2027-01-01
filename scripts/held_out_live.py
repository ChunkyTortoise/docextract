"""A live accuracy run on 30 real documents the project had not used, under a hard spend cap.

Paid. Read evals/held_out_live/PLAN.md first, or evals/held_out_second/PLAN.md for the second run,
which every command below does with --second. Each document goes through the real upload route and
worker function. The two-pass setting runs live. The one-pass setting is then run offline on the
saved replies, so both are scored on the same model output and the second costs nothing.

    python scripts/held_out_live.py dry-run
    python scripts/held_out_live.py run --limit 1
    python scripts/held_out_live.py run
    python scripts/held_out_live.py publish
    python scripts/held_out_live.py score
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import functools
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

REPO = Path(__file__).resolve().parents[1]
HERE = REPO / "evals" / "held_out_live"
for folder in (REPO, HERE):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import httpx  # noqa: E402
import httpx2  # noqa: E402  (the Anthropic SDK takes transports from this package)
import scoring  # noqa: E402
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient  # noqa: E402
from arq import Retry  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.services.claude_extractor import CONFIDENCE_FIELD  # noqa: E402
from app.services.cost_tracker import COST_PER_1K_TOKENS  # noqa: E402
from app.services.model_router import reset_shared_routers  # noqa: E402
from app.services.prompt_config import prompt_fingerprint  # noqa: E402
from scripts.spend_guard import SpendGuard, worst_case_usd  # noqa: E402

CLASSIFY_MODEL = "claude-haiku-4-5-20251001"
EXTRACT_MODEL = "claude-sonnet-4-6"
LEDGER_NAME = f"{CLASSIFY_MODEL} + {EXTRACT_MODEL}"
# USD per 1,000 tokens, read from the price page on 2026-12-29. The app has no cache prices for
# these two models, so they are added in this process only.
CACHE_PRICES = {
    CLASSIFY_MODEL: {
        "cache_write_5m": "0.00125",
        "cache_write_1h": "0.002",
        "cache_read": "0.0001",
    },
    EXTRACT_MODEL: {"cache_write_5m": "0.00375", "cache_write_1h": "0.006", "cache_read": "0.0003"},
}
APPROVED_MAX_USD = Decimal("5")  # everything included: first document, retries, restarts
WORK = HERE / "data" / "run"
EVIDENCE = REPO / "docs" / "evidence" / "2026-12-29-held-out"
BRANCH = "origin/eval/held-out-live"
SECOND = {
    "HERE": REPO / "evals" / "held_out_second",
    "WORK": REPO / "evals" / "held_out_second" / "data" / "run",
    "EVIDENCE": REPO / "docs" / "evidence" / "2026-12-31-held-out-second",
    "BRANCH": "origin/eval/held-out-second",
    "APPROVED_MAX_USD": Decimal("3"),
}
MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}
# Dry-run assumptions, printed with the estimate.
BYTES_PER_TOKEN = Decimal("3.5")
OUTPUT_TOKENS = {"classify": 100, "extract": 1500, "correct": 800}


def _write(path: Path, data: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    temporary.replace(path)


def reply_key(doc_id: str | None, payload: dict[str, Any]) -> tuple[str | None, str]:
    """The document is part of the key: two unreadable photos can send the same request."""
    return doc_id, hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def paid_replies(calls: list[dict[str, Any]]) -> dict[tuple[str | None, str], dict[str, Any]]:
    return {reply_key(c["case_id"], c["request_body"]): c for c in calls if c["measured_usd"]}


def operation(payload: dict[str, Any]) -> str:
    names = {tool.get("name") for tool in payload.get("tools") or []}
    if "classify_document" in names:
        return "classify"
    return "correct" if "apply_corrections" in names else "extract"


@contextlib.contextmanager
def cache_prices() -> Iterator[None]:
    before = {model: dict(COST_PER_1K_TOKENS[model]) for model in CACHE_PRICES}
    for model, prices in CACHE_PRICES.items():
        COST_PER_1K_TOKENS[model].update({k: Decimal(v) for k, v in prices.items()})
    try:
        yield
    finally:
        for model, prices in before.items():
            COST_PER_1K_TOKENS[model].clear()
            COST_PER_1K_TOKENS[model].update(prices)


class SavedReplies(httpx2.AsyncBaseTransport):
    """Answer a request already paid for from disk. Anything else goes to inner, or is an error."""

    def __init__(
        self, calls: list[dict[str, Any]], inner: httpx2.AsyncBaseTransport | None
    ) -> None:
        self.replies = paid_replies(calls)
        self.doc_id: str | None = None
        self.inner = inner
        self.misses: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        saved = self.replies.get(reply_key(self.doc_id, payload))
        if saved is not None:
            headers = {"content-type": "application/json", "request-id": saved["request_id"] or ""}
            return httpx2.Response(
                200, headers=headers, content=saved["response_body"].encode(), request=request
            )
        if self.inner is None:
            self.misses.append(operation(payload))
            raise httpx2.ConnectError("no saved reply for this request", request=request)
        return await self.inner.handle_async_request(request)


class TwoModelGuard(SpendGuard):
    """SpendGuard for the two models of the shipped path, able to go on after a crash."""

    def __init__(self, max_usd: Decimal, ledger: Path, raw_dir: Path) -> None:
        super().__init__(LEDGER_NAME, max_usd, ledger, raw_dir)
        # Numbering goes on after the saved calls, so a restart never writes over one.
        self.calls = [json.loads(p.read_text()) for p in sorted(raw_dir.glob("*.json"))]
        self.already_paid = paid_replies(self.calls)

    @contextlib.contextmanager
    def _named(self, model: str) -> Iterator[None]:
        before, self.model = self.model, model
        try:
            yield
        finally:
            self.model = before

    def reserve(self, payload: dict[str, Any], body_bytes: int) -> Decimal:
        if payload.get("model") not in CACHE_PRICES:
            self._stop(f"unpriced call to {payload.get('model')!r} refused")
        with self._named(payload["model"]):
            return super().reserve(payload, body_bytes)

    def _settle(self, call: dict[str, Any], worst: Decimal) -> None:
        with self._named(call["request_body"]["model"]):
            super()._settle(call, worst)

    def _count(self, usd: Decimal) -> None:
        with self._named(LEDGER_NAME):
            super()._count(usd)

    async def _on_request(self, request: Any) -> None:
        if (
            request.url.path.endswith("/v1/messages")
            and reply_key(self.case_id, json.loads(request.content)) in self.already_paid
        ):
            return
        await super()._on_request(request)

    async def _on_response(self, response: Any) -> None:
        if id(response.request) in self._open:
            await super()._on_response(response)


class Pipeline:
    """The real upload route and worker function. Database, Redis and storage are in memory."""

    def __init__(self, http: Any, sessions: Any, redis: Any, stopped: Callable[[], Any]) -> None:
        self.http, self.sessions, self.redis, self.stopped = http, sessions, redis, stopped

    async def process(self, doc: dict[str, Any]) -> dict[str, Any]:
        from app.models.job import ExtractionJob
        from app.models.record import ExtractedRecord
        from worker.tasks import EXTRACTION_MAX_TRIES, process_document

        reset_shared_routers()  # an earlier failure must not skip this document
        path = Path(doc["path"])
        started = time.perf_counter()
        response = await self.http.post(
            "/api/v1/documents/upload",
            files={"file": (doc["file"], path.read_bytes(), MIME[path.suffix])},
        )
        row: dict[str, Any] = {
            "id": doc["id"],
            "error": None,
            "document_type": None,
            "confidence": None,
            "needs_review": None,
            "review_reason": None,
            "extracted_data": None,
        }
        if response.status_code != 202:
            row["error"] = f"upload answered HTTP {response.status_code}"
            row["seconds"] = round(time.perf_counter() - started, 2)
            return row
        job_id = response.json()["job_id"]
        for attempt in range(1, EXTRACTION_MAX_TRIES + 1):
            try:
                await process_document({"redis": self.redis, "job_try": attempt}, job_id)
                break
            except Retry:
                if self.stopped():
                    break
                await asyncio.sleep(attempt)
            except Exception as exc:  # the last try raises after it marks the job failed
                row["error"] = type(exc).__name__
                break
        row["seconds"] = round(time.perf_counter() - started, 2)
        async with self.sessions() as db:
            job = (
                await db.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
            ).scalar_one()
            record = (
                await db.execute(select(ExtractedRecord).where(ExtractedRecord.job_id == job.id))
            ).scalar_one_or_none()
            if record is None:
                row["error"] = row["error"] or f"job {job.status}: {job.error_message}"
                return row
            # Parser tables are not model output and are not scored.
            data = {k: v for k, v in record.extracted_data.items() if k != "tables"}
            row.update(
                document_type=record.document_type,
                confidence=record.confidence_score,
                needs_review=record.needs_review,
                review_reason=record.review_reason,
                extracted_data=data,
            )
        return row


@contextlib.asynccontextmanager
async def pipeline(
    client: Callable[..., AsyncAnthropic], stopped: Callable[[], Any] = lambda: None
) -> AsyncIterator[Pipeline]:
    import fakeredis.aioredis
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.dependencies import get_arq_pool, get_db, get_redis, get_storage
    from app.main import create_app
    from app.models import APIKey
    from app.utils.hashing import hash_api_key
    from tests import conftest

    app = create_app()
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(conftest._create_tables)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    storage, redis = conftest.FakeStorageBackend(), fakeredis.aioredis.FakeRedis()
    async with sessions() as db:
        db.add(
            APIKey(
                id="00000000-0000-4000-8000-000000000001",
                name="held-out-run",
                role="admin",
                key_hash=hash_api_key(conftest.TEST_API_KEY),
                is_active=True,
                rate_limit_per_minute=1000,
            )
        )
        await db.commit()

    async def database() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    async def embed(inputs: list[str], **_: Any) -> list[list[float]]:
        # Runs after extraction and needs another provider's key. It cannot change an answer.
        return [[0.01] * 768 for _ in inputs]

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_arq_pool] = lambda: AsyncMock()
    with (
        patch("worker.tasks.AsyncSessionLocal", sessions),
        patch("app.dependencies.get_storage", AsyncMock(return_value=storage)),
        patch("app.services.embedder.embed_batch", embed),
        patch("app.services.classifier.AsyncAnthropic", client),
        patch("app.services.claude_extractor.AsyncAnthropic", client),
        # No fallback model, or the results would mix models.
        patch.object(settings, "classification_models", [CLASSIFY_MODEL]),
        patch.object(settings, "extraction_models", [EXTRACT_MODEL]),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"X-API-Key": conftest.TEST_API_KEY},
        ) as http:
            yield Pipeline(http, sessions, redis, stopped)
    await engine.dispose()


def call_rows(calls: list[dict[str, Any]], doc_id: str) -> list[dict[str, Any]]:
    rows = []
    for call in calls:
        if call["case_id"] != doc_id:
            continue
        seconds = None
        if call.get("received_at"):
            sent, received = (datetime.fromisoformat(call[k]) for k in ("sent_at", "received_at"))
            seconds = round((received - sent).total_seconds(), 2)
        rows.append(
            {
                "file": f"raw/{call['call']:04d}.json",
                "operation": operation(call["request_body"]),
                "model": call["request_body"]["model"],
                "status": call["status"],
                "usd": call["measured_usd"],
                "seconds": seconds,
            }
        )
    return rows


async def run_two_pass(
    docs: list[dict[str, Any]],
    work: Path,
    manifest: dict[str, Any],
    max_usd: Decimal | None = None,
    limit: int | None = None,
    inner: httpx2.AsyncBaseTransport | None = None,
    announce: Callable[[str], None] = lambda doc_id: None,
) -> int:
    """Run documents not finished yet. 0: all asked for are done. 3: the guard stopped the run."""
    max_usd = APPROVED_MAX_USD if max_usd is None else max_usd
    if not 0 < max_usd <= APPROVED_MAX_USD:
        raise ValueError(f"the cap must be above 0 and at most {APPROVED_MAX_USD}")
    raw = work / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    with (work / "run.lock").open("w") as lock, cache_prices():
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # two runs must not share one budget
        saved = work / "manifest.json"
        if saved.exists():
            before = json.loads(saved.read_text())
            changed = [k for k in manifest if k != "started_at" and before.get(k) != manifest[k]]
            if changed:
                raise ValueError(f"this run began with other settings: {', '.join(changed)}")
        else:
            _write(saved, manifest)
        guard = TwoModelGuard(max_usd, work / "ledger.json", raw)
        transport = SavedReplies(guard.calls, inner or httpx2.AsyncHTTPTransport())
        rows_file = work / "two_pass.json"
        rows = json.loads(rows_file.read_text()) if rows_file.exists() else []
        finished = {row["id"] for row in rows}

        def client(**kwargs: Any) -> AsyncAnthropic:
            http_client = DefaultAsyncHttpxClient(event_hooks=guard.hooks, transport=transport)
            return AsyncAnthropic(http_client=http_client, **kwargs)

        async with pipeline(client, lambda: guard.stopped) as real:
            for number, doc in enumerate(docs[:limit], 1):
                if doc["id"] in finished:
                    continue
                guard.case_id = transport.doc_id = doc["id"]
                announce(doc["id"])
                row = await real.process(doc)
                # The correction pass swallows a refused call, so ask the guard, not the row.
                if guard.stopped:
                    _write(work / "stopped.json", {"at": doc["id"], "reason": guard.stopped})
                    print(f"STOPPED at {doc['id']}: {guard.stopped}")
                    return 3
                row["calls"] = call_rows(guard.calls, doc["id"])
                row["second_pass"] = any(c["operation"] == "correct" for c in row["calls"])
                rows.append(row)
                _write(rows_file, rows)
                print(
                    f"[{number:>2}] {doc['id']} {row['error'] or 'stored'}, {guard.counted:.4f} USD"
                )
        print(f"counted against the cap: {guard.counted:.4f} of {max_usd} USD")
    return 0


async def replay_one_pass(docs: list[dict[str, Any]], work: Path) -> list[dict[str, Any]]:
    """The same documents with the second pass turned off, answered only from the saved replies."""
    calls = [json.loads(p.read_text()) for p in sorted((work / "raw").glob("*.json"))]
    two = {row["id"]: row for row in json.loads((work / "two_pass.json").read_text())}
    transport = SavedReplies(calls, None)

    def client(**kwargs: Any) -> AsyncAnthropic:
        kwargs["max_retries"] = 0
        return AsyncAnthropic(http_client=DefaultAsyncHttpxClient(transport=transport), **kwargs)

    rows = []
    zero = dict.fromkeys(settings.confidence_thresholds, 0.0)
    with (
        patch.object(settings, "confidence_thresholds", zero),
        patch.object(settings, "extraction_confidence_threshold", 0.0),
    ):
        async with pipeline(client, lambda: transport.misses) as real:
            for doc in docs:
                live = two.get(doc["id"])
                if live is None:
                    continue
                first = [c for c in live["calls"] if c["operation"] != "correct"]
                if live["error"]:  # it failed before a second pass could matter
                    rows.append({**live, "calls": first, "second_pass": False})
                    continue
                transport.doc_id = doc["id"]
                row = await real.process(doc)
                if transport.misses:
                    raise RuntimeError(f"{doc['id']}: a request with no saved reply was asked for")
                extra = sum(c["seconds"] or 0 for c in live["calls"] if c["operation"] == "correct")
                row.update(
                    seconds=round(live["seconds"] - extra, 2), calls=first, second_pass=False
                )
                if not live["second_pass"] and row["extracted_data"] != live["extracted_data"]:
                    raise RuntimeError(f"{doc['id']}: the replay does not repeat the live record")
                rows.append(row)
    _write(work / "one_pass.json", rows)
    return rows


class KeyAnswers(httpx2.AsyncBaseTransport):
    """Free stand-in for the API: answers from the answer key, with a low confidence."""

    def __init__(self, key: dict[str, Any], current: Callable[[], str], confidence: float) -> None:
        self.key, self.current, self.confidence = key, current, confidence

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        entry, kind = self.key[self.current()], operation(payload)
        if kind == "classify":
            name = "classify_document"
            answer = {"document_type": entry["doc_type"], "confidence": 0.99, "reasoning": "dry"}
        elif kind == "correct":
            name, answer = "apply_corrections", {"corrections": {}, "reasoning": "dry"}
        else:
            name = payload["tools"][0]["name"]
            fields = {k: v[0] if isinstance(v, list) else v for k, v in entry["fields"].items()}
            if entry["doc_type"] == "receipt":
                del fields["item_totals"]
                fields["items"] = [{"total": float(v)} for v in entry["fields"]["item_totals"]]
            for money in scoring.MONEY & fields.keys():
                fields[money] = None if fields[money] is None else float(fields[money])
            answer = {**fields, CONFIDENCE_FIELD: self.confidence}
        body = {
            "id": "msg_dry",
            "type": "message",
            "role": "assistant",
            "model": payload["model"],
            "content": [{"type": "tool_use", "id": "toolu_dry", "name": name, "input": answer}],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 10},
        }
        return httpx2.Response(200, json=body, request=request)


def estimate(calls: list[dict[str, Any]]) -> dict[str, dict[str, Decimal]]:
    """Expected and worst list price by operation. The second pass is counted for every document."""
    totals = {op: {"expected": Decimal(0), "worst": Decimal(0)} for op in OUTPUT_TOKENS}
    with cache_prices():
        for call in calls:
            payload = call["request_body"]
            size, op = len(json.dumps(payload).encode()), operation(payload)
            price = COST_PER_1K_TOKENS[payload["model"]]
            totals[op]["expected"] += (
                size / BYTES_PER_TOKEN * price["input"] + OUTPUT_TOKENS[op] * price["output"]
            ) / 1000
            totals[op]["worst"] += worst_case_usd(payload, size)
    return totals


async def dry_run(docs: list[dict[str, Any]], key: dict[str, Any]) -> dict[str, Any]:
    """No network. Also proves that a perfect answer scores 100% through the real path."""
    with tempfile.TemporaryDirectory() as folder:
        work, current = Path(folder), {"id": ""}
        answers = KeyAnswers(key, lambda: current["id"], 0.5)
        note = functools.partial(current.__setitem__, "id")  # which document is asked about
        if await run_two_pass(docs, work, {"dry": True}, inner=answers, announce=note):
            raise RuntimeError("the dry run was stopped")
        calls = [json.loads(p.read_text()) for p in sorted((work / "raw").glob("*.json"))]
        two = json.loads((work / "two_pass.json").read_text())
        one = await replay_one_pass(docs, work)
    letters_sent = {}
    for call in calls:
        if operation(call["request_body"]) == "extract":
            text = json.dumps(call["request_body"]["messages"], ensure_ascii=False)
            text = text.partition("<untrusted_document>")[2].partition("</untrusted_document>")[0]
            letters_sent[call["case_id"]] = sum(c.isalnum() for c in text.replace("\\n", " "))
    return {
        "letters_sent": letters_sent,
        "estimate": estimate(calls),
        "one_pass": scoring.summary(key, one),
        "two_pass": scoring.summary(key, two),
    }


def load_documents() -> list[dict[str, Any]]:
    docs = json.loads((HERE / "documents.json").read_text())["documents"]
    for doc in docs:
        path = HERE / "data" / "docs" / doc["file"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != doc["sha256"]:
            raise SystemExit(f"{doc['id']}: the file is not the one in documents.json")
        doc["path"] = str(path)
    return docs


def load_key() -> dict[str, Any]:
    return json.loads((HERE / "answer_key.json").read_text())["documents"]


def build_manifest() -> dict[str, Any]:
    """Refuse to start unless the plan, key and code are committed and pushed."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(REPO), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("ls-files", "--error-unmatch", "scripts/held_out_live.py", str(HERE / "PLAN.md"))
    git("ls-files", "--error-unmatch", str(HERE / "answer_key.json"))
    if git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("uncommitted changes: commit first, so the manifest names the real code")
    commit = git("rev-parse", "HEAD")
    if git("rev-parse", BRANCH) != commit:
        raise SystemExit(f"{BRANCH} is not at {commit}: push first")
    if not settings.anthropic_api_key:
        raise SystemExit("ANTHROPIC_API_KEY is not set")
    prices = {m: {k: str(v) for k, v in COST_PER_1K_TOKENS[m].items()} for m in CACHE_PRICES}
    return {
        "started_at": datetime.now(UTC).isoformat(),
        "commit": commit,
        "main_commit": git("merge-base", "HEAD", "origin/main"),
        "models": {"classify": CLASSIFY_MODEL, "extract": EXTRACT_MODEL},
        "max_usd": str(APPROVED_MAX_USD),
        "documents_sha256": hashlib.sha256((HERE / "documents.json").read_bytes()).hexdigest(),
        "answer_key_sha256": hashlib.sha256((HERE / "answer_key.json").read_bytes()).hexdigest(),
        "prompt_fingerprint": prompt_fingerprint(),
        "confidence_thresholds": settings.confidence_thresholds,
        "usd_per_1k_tokens": {m: {**prices[m], **CACHE_PRICES[m]} for m in CACHE_PRICES},
        "packages": {n: version(n) for n in ("anthropic", "instructor", "opencv-python-headless")},
        "tesseract": subprocess.run(
            ["tesseract", "--version"], check=True, capture_output=True, text=True
        ).stdout.splitlines()[0],
    }


def redact(value: Any, rules: list[list[str]]) -> Any:
    if isinstance(value, str):
        for pattern, marker in rules:
            value = re.sub(pattern, marker, value, flags=re.IGNORECASE)
        return value
    if isinstance(value, list):
        return [redact(v, rules) for v in value]
    if isinstance(value, dict):
        return {k: redact(v, rules) for k, v in value.items()}
    return value


def publish(
    work: Path,
    out: Path,
    rules: list[list[str]],
    secret: str | None,
    expected: Sequence[str] = (),
) -> None:
    """Copy the run to the evidence folder with a private person's name and address taken out.

    A run with no finished document, or without the replay of those it finished, is refused
    before anything is written. A run short of the expected documents is called partial.
    """

    def saved(name: str) -> Any:
        path = work / name
        return json.loads(path.read_text()) if path.exists() else None

    stopped, two, one = saved("stopped.json"), saved("two_pass.json"), saved("one_pass.json")
    why = f" (stopped at {stopped['at']}: {stopped['reason']})" if stopped else ""
    if not two:
        raise SystemExit(f"no document finished{why}: nothing was published")
    finished = [row["id"] for row in two]
    if one is None or [row["id"] for row in one] != finished:
        raise SystemExit(
            f"one_pass.json does not hold the {len(finished)} finished documents{why}: "
            f"`run --limit {len(finished)}` replays them without a new call, "
            "nothing was published"
        )
    run = {
        "manifest": saved("manifest.json"),
        "ledger": saved("ledger.json"),
        "stopped": stopped,
        "two_pass": two,
        "one_pass": one,
    }
    (out / "raw").mkdir(parents=True, exist_ok=True)
    files = {out / "run.json": run}
    for path in sorted((work / "raw").glob("*.json")):
        files[out / "raw" / path.name] = json.loads(path.read_text())
    for target, content in files.items():
        clean = redact(content, rules)
        if secret and secret in json.dumps(clean):
            raise SystemExit(f"{target.name} holds the API key: nothing more was written")
        _write(target, clean)
    print(f"{len(files)} files in {out}")
    missing = [doc_id for doc_id in expected if doc_id not in finished]
    if missing:
        print(f"PARTIAL run: {len(finished)} of {len(expected)} documents finished{why}")


def score(out: Path, key: dict[str, Any]) -> dict[str, Any]:
    run = json.loads((out / "run.json").read_text())
    one, two = run["one_pass"], run["two_pass"]
    result = {
        "commit": run["manifest"]["commit"],
        "stopped": run["stopped"],
        "not_run": [i for i in key if i not in {row["id"] for row in two}],
        "counted_usd": run["ledger"]["counted_usd"],
        "two_pass": scoring.summary(key, two),
        "one_pass": scoring.summary(key, one),
        "comparison": scoring.compare(key, one, two),
        "diagnostics_two_pass": scoring.diagnostics(key, two),
        "by_source": {
            kind: {
                name: scoring.summary(key, [r for r in rows if key[r["id"]]["doc_type"] == kind])
                for name, rows in (("two_pass", two), ("one_pass", one))
            }
            for kind in scoring.FIELDS
        },
    }
    _write(out / "results.json", result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("dry-run", "run", "publish", "score"))
    parser.add_argument("--limit", type=int, help="run: only the first N documents")
    parser.add_argument("--second", action="store_true", help="the second run and its $3 cap")
    args = parser.parse_args(argv)
    if args.second:
        globals().update(SECOND)
    key = load_key()
    if args.command == "score":
        result = score(EVIDENCE, key)
        brief = {k: v for k, v in result.items() if k != "by_source"}
        print(json.dumps(brief, indent=1, ensure_ascii=False))
        return 0
    docs = load_documents()
    if args.command == "dry-run":
        report = asyncio.run(dry_run(docs, key))
        costs = report["estimate"]
        for kind in ("expected", "worst"):
            one = costs["classify"][kind] + costs["extract"][kind]
            print(
                f"{kind}: one pass {one:.2f} USD, two passes {one + costs['correct'][kind]:.2f} USD"
            )
        print(
            f"expected uses {BYTES_PER_TOKEN} bytes a token and output tokens {OUTPUT_TOKENS}; "
            "two passes counts the second pass on every document"
        )
        print("letters and digits of document text in the extract request:")
        for doc_id, count in report["letters_sent"].items():
            print(f"  {doc_id:<42} {count:>6}")
        for name in ("one_pass", "two_pass"):
            s = report[name]
            print(f"perfect answers, {name}: {s['fields_right']} of {s['fields']} fields right")
        return 0 if report["two_pass"]["fields_right"] == report["two_pass"]["fields"] else 1
    if args.command == "run":
        code = asyncio.run(run_two_pass(docs, WORK, build_manifest(), limit=args.limit))
        if (WORK / "two_pass.json").exists():
            asyncio.run(replay_one_pass(docs, WORK))
        return code
    rules = json.loads((HERE / "data" / "redactions.json").read_text())
    publish(WORK, EVIDENCE, rules, settings.anthropic_api_key, [d["id"] for d in docs])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
