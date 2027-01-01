"""The worker's transactions stay short, on the migrated PostgreSQL schema (marker: pg).

SQLite has no row locks and one shared connection, so nothing here can be shown on it.
The real pipeline runs; the parser, the models and the embedder are stand-ins.
"""

from __future__ import annotations

import asyncio
import importlib
import uuid
from unittest.mock import AsyncMock

import pytest
from arq import Retry
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.schemas.events import JobStatus
from app.services.claude_extractor import ExtractionResult
from app.services.llm_tracer import trace_llm_call
from tests.integration.test_pg_document_delete import (  # noqa: F401  (fixtures)
    _delete,
    _fake_models,
    _file,
    _sql,
    _upload,
    client,
    engine,
    pytestmark,
    storage,
)

EXTRACTION_MAX_TRIES = 3

# Longer than any route needs, far shorter than a wait for a model call to end.
PROMPT = 5


class _BlockedExtract:
    """A model call that stays open until the test lets it finish."""

    def __init__(self) -> None:
        self.calls = 0
        self.reached, self.resume = asyncio.Event(), asyncio.Event()

    async def __call__(self, *args, **kwargs) -> ExtractionResult:
        self.calls += 1
        if self.calls == 1:
            self.reached.set()
            await self.resume.wait()
        return ExtractionResult(data={}, confidence=0.9)


@pytest.fixture
def pipeline(engine, storage, test_redis, monkeypatch):  # noqa: F811
    _fake_models(monkeypatch, engine, storage)
    extract = _BlockedExtract()
    monkeypatch.setattr("app.services.claude_extractor.extract", extract)
    process_document = importlib.import_module("worker.tasks").process_document

    def deliver(ids: dict, job_try: int = 1) -> asyncio.Task:
        ctx = {"redis": test_redis, "job_try": job_try}
        return asyncio.create_task(process_document(ctx, str(ids["job"])))

    return extract, deliver


async def _reach(extract: _BlockedExtract) -> None:
    await asyncio.wait_for(extract.reached.wait(), timeout=10)


async def _finish(extract: _BlockedExtract, *runs: asyncio.Task) -> list:
    extract.resume.set()
    return await asyncio.wait_for(asyncio.gather(*runs, return_exceptions=True), timeout=20)


async def _cancel(client, ids: dict):  # noqa: F811
    return await client.patch(f"/api/v1/jobs/{ids['job']}", json={"action": "cancel"})


async def _status(engine, ids: dict) -> str:  # noqa: F811
    rows = await _sql(engine, "SELECT status FROM extraction_jobs WHERE id = :job", job=ids["job"])
    return rows[0][0]


async def _records(engine, ids: dict) -> int:  # noqa: F811
    rows = await _sql(
        engine, "SELECT count(*) FROM extracted_records WHERE job_id = :job", job=ids["job"]
    )
    return rows[0][0]


async def test_stage_is_visible_while_a_model_call_runs(client, engine, storage, pipeline):  # noqa: F811
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    run = deliver(ids)
    try:
        await _reach(extract)
        shown = await client.get(f"/api/v1/jobs/{ids['job']}")
        assert shown.json()["status"] == JobStatus.EXTRACTING_DATA.value
        assert shown.json()["started_at"] is not None
    finally:
        (result,) = await _finish(extract, run)
    assert result["status"] == JobStatus.NEEDS_REVIEW.value, result


async def test_no_transaction_is_open_while_a_model_call_runs(
    engine, storage, pipeline, monkeypatch  # noqa: F811
):
    """One stage can make two calls, extract and correct. The first one's trace is committed."""
    extract, deliver = pipeline

    async def two_calls(content, doc_type, schema_class, db=None, deadline=None):
        async with trace_llm_call(db, "test-model", "extract"):
            pass
        return await extract()

    monkeypatch.setattr("app.services.claude_extractor.extract", two_calls)
    ids = await _upload(engine, storage)
    run = deliver(ids)
    try:
        await _reach(extract)
        open_transactions = await _sql(
            engine,
            "SELECT query FROM pg_stat_activity WHERE datname = current_database() "
            "AND state LIKE 'idle in transaction%'",
        )
        assert open_transactions == []
        assert (await _sql(engine, "SELECT count(*) FROM llm_traces"))[0][0] == 1
    finally:
        await _finish(extract, run)


async def test_cancel_during_a_model_call_is_quick_and_leaves_no_record(
    client, engine, storage, pipeline, monkeypatch  # noqa: F811
):
    embedded = []

    async def embed_batch(texts, db=None, deadline=None):
        embedded.append(texts)
        return [[1.0] + [0.0] * 767 for _ in texts]

    monkeypatch.setattr("app.services.embedder.embed_batch", embed_batch)
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    run = deliver(ids)
    try:
        await _reach(extract)
        response = await asyncio.wait_for(_cancel(client, ids), timeout=PROMPT)
        assert response.status_code == 200, response.text
        assert await _status(engine, ids) == "cancelled"
    finally:
        (result,) = await _finish(extract, run)

    assert result["status"] == "cancelled", result
    assert await _status(engine, ids) == "cancelled"
    assert await _records(engine, ids) == 0
    assert embedded == [], "no stage after the cancelled one may start"


async def test_cancel_during_the_last_model_call_leaves_no_record(
    client, engine, storage, pipeline, monkeypatch  # noqa: F811
):
    """No stage change follows the embedding, so the check before the insert has to see it."""
    extract, deliver = pipeline
    extract.resume.set()
    ids = await _upload(engine, storage)
    responses = []

    async def cancelled_meanwhile(texts, db=None, deadline=None):
        responses.append(await asyncio.wait_for(_cancel(client, ids), timeout=PROMPT))
        return [[1.0] + [0.0] * 767 for _ in texts]

    monkeypatch.setattr("app.services.embedder.embed_batch", cancelled_meanwhile)
    (result,) = await _finish(extract, deliver(ids))

    assert [r.status_code for r in responses] == [200], result
    assert result["status"] == "cancelled", result
    assert await _status(engine, ids) == "cancelled"
    assert await _records(engine, ids) == 0


@pytest.mark.parametrize("status", ["completed", "needs_review", "failed", "cancelled"])
async def test_a_finished_job_cannot_be_cancelled(client, engine, storage, status):  # noqa: F811
    ids = await _upload(engine, storage, status=status)

    response = await _cancel(client, ids)

    assert response.status_code == 409, response.text
    assert await _status(engine, ids) == status


async def test_cancel_waits_for_a_job_that_is_finishing(client, engine, storage):  # noqa: F811
    """The cancel read its status before the worker's last commit and must not overwrite it."""
    ids = await _upload(engine, storage, status="embedding")

    async with engine.connect() as worker:
        last = await worker.begin()
        await worker.execute(
            text("UPDATE extraction_jobs SET status = 'needs_review' WHERE id = :job"),
            {"job": ids["job"]},
        )
        cancel = asyncio.create_task(_cancel(client, ids))
        await _until_waiting_on_a_lock(engine)
        await last.commit()
        response = await asyncio.wait_for(cancel, timeout=PROMPT)

    assert response.status_code == 409, response.text
    assert await _status(engine, ids) == "needs_review"


async def _until_waiting_on_a_lock(engine) -> None:  # noqa: F811
    for _ in range(200):
        waiting = await _sql(
            engine,
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'",
        )
        if waiting[0][0]:
            return
        await asyncio.sleep(0.02)
    pytest.fail("nothing waited on a lock")


async def test_second_delivery_waits_and_makes_no_second_call(engine, storage, pipeline):  # noqa: F811
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    first = deliver(ids)
    await _reach(extract)
    second = deliver(ids)
    try:
        await _until_waiting_on_a_lock(engine)
        assert not second.done()
    finally:
        results = await _finish(extract, first, second)

    assert [r["status"] for r in results] == ["needs_review", "duplicate_ignored"]
    assert results[1]["record_id"] == results[0]["record_id"]
    assert extract.calls == 1
    assert await _records(engine, ids) == 1


async def test_a_delivery_stopped_while_it_waits_leaves_no_lock(engine, storage, pipeline):  # noqa: F811
    """A worker slot can reach its timeout before the first delivery has finished."""
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    first = deliver(ids)
    await _reach(extract)
    second = deliver(ids)
    try:
        await _until_waiting_on_a_lock(engine)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
    finally:
        (result,) = await _finish(extract, first)

    assert result["status"] == "needs_review", result
    third = await asyncio.wait_for(deliver(ids), timeout=10)
    assert third["status"] == "duplicate_ignored"
    assert extract.calls == 1


@pytest.mark.parametrize("ending", ["pg_cancel_backend", "pg_terminate_backend"])
@pytest.mark.parametrize(("job_try", "outcome"), [(1, Retry), (EXTRACTION_MAX_TRIES, DBAPIError)])
async def test_a_delivery_that_never_got_the_lock_leaves_the_job_alone(
    engine, storage, pipeline, monkeypatch, job_try, outcome, ending  # noqa: F811
):
    """The server ends the wait: a statement or lock timeout, or a dropped connection."""
    published = []

    async def record_event(redis, job_id, event):
        published.append(event["status"])

    monkeypatch.setattr(importlib.import_module("worker.events"), "publish_event", record_event)
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    row = "SELECT status, error_message FROM extraction_jobs WHERE id = :job"
    first = deliver(ids)
    await _reach(extract)
    second = deliver(ids, job_try)
    try:
        await _until_waiting_on_a_lock(engine)
        ended = await _sql(
            engine, f"SELECT {ending}(pid) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        )
        assert ended == [(True,)]
        await asyncio.wait({second}, timeout=10)
        during = await _sql(engine, row, job=ids["job"])
    finally:
        (result, late) = await _finish(extract, first, second)

    assert during == [("extracting_data", None)]
    assert isinstance(late, outcome), late
    assert result["status"] == "needs_review", result
    assert await _sql(engine, row, job=ids["job"]) == [("needs_review", None)]
    assert "failed" not in published
    assert extract.calls == 1
    assert await _records(engine, ids) == 1


async def test_lost_connection_then_redelivery_gives_one_record(engine, storage, pipeline):  # noqa: F811
    """The server drops every connection of a worker that goes on running without its lock."""
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    first = deliver(ids)
    await _reach(extract)
    try:
        killed = await _sql(
            engine,
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()",
        )
        assert killed, "the running job held no connection"
        redelivered = await asyncio.wait_for(deliver(ids), timeout=10)
        assert redelivered["status"] == "needs_review", redelivered
    finally:
        await _finish(extract, first)

    assert await _status(engine, ids) == "needs_review"
    assert await _records(engine, ids) == 1


async def test_stopped_worker_frees_the_job(client, engine, storage, pipeline):  # noqa: F811
    """ARQ cancels the task at its timeout. The next delivery must not wait for ever."""
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    first = deliver(ids)
    await _reach(extract)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await _records(engine, ids) == 0

    result = await asyncio.wait_for(deliver(ids), timeout=10)

    assert result["status"] == "needs_review", result
    assert await _records(engine, ids) == 1


async def test_delete_during_a_model_call_is_refused(client, engine, storage, pipeline):  # noqa: F811
    extract, deliver = pipeline
    ids = await _upload(engine, storage)
    run = deliver(ids)
    try:
        await _reach(extract)
        response = await asyncio.wait_for(_delete(client, ids["doc"]), timeout=PROMPT)
        assert response.status_code == 409, response.text
        assert _file(storage, ids).exists()
    finally:
        (result,) = await _finish(extract, run)
    assert result["status"] == "needs_review", result
    assert (await _delete(client, ids["doc"])).status_code == 204


async def test_finished_jobs_leave_no_lock_in_the_connection_pool(
    storage, test_redis, monkeypatch, engine  # noqa: F811
):
    """The app's pool keeps connections open, and a session lock lives as long as they do."""
    ids = await _upload(engine, storage)
    pooled = create_async_engine(engine.url, pool_size=5)
    try:
        _fake_models(monkeypatch, pooled, storage)
        process_document = importlib.import_module("worker.tasks").process_document
        result = await process_document({"redis": test_redis}, str(ids["job"]))
        assert result["status"] == "needs_review", result
        held = await _sql(
            engine,
            "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
            "WHERE d.datname = current_database() AND l.locktype = 'advisory'",
        )
        assert held[0][0] == 0
    finally:
        await pooled.dispose()


async def test_recovery_leaves_a_job_that_is_finishing(engine, storage, monkeypatch):  # noqa: F811
    main = importlib.import_module("worker.main")
    monkeypatch.setattr(
        "app.models.database.AsyncSessionLocal",
        lambda: AsyncSession(engine, expire_on_commit=False),
    )
    finishing = await _upload(engine, storage, status="embedding")
    dead = await _upload(engine, storage, status="embedding", path=f"documents/{uuid.uuid4()}/b")
    await _sql(engine, "UPDATE extraction_jobs SET started_at = now() - interval '1 day'")
    redis = AsyncMock()

    async with engine.connect() as worker:
        last = await worker.begin()
        await worker.execute(
            text("UPDATE extraction_jobs SET status = 'completed' WHERE id = :job"),
            {"job": finishing["job"]},
        )
        recovery = asyncio.create_task(main.recover_stale_jobs(redis))
        await asyncio.wait({recovery}, timeout=1)
        await last.commit()
        await asyncio.wait_for(recovery, timeout=PROMPT)

    assert await _status(engine, finishing) == "completed"
    assert await _status(engine, dead) == "queued"
    assert [c.args[1] for c in redis.enqueue_job.await_args_list] == [str(dead["job"])]
