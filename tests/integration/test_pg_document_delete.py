"""DELETE /documents/{id} against the migrated PostgreSQL schema (marker: pg).

The default SQLite suite does not enforce foreign keys, so deletion is checked
here: real constraints from Alembic, the real route and a real file on disk.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.dependencies import get_db, get_redis, get_storage
from app.models.embedding import DocumentEmbedding
from app.schemas.events import JobStatus
from app.services.classifier import ClassificationResult
from app.services.claude_extractor import ExtractionResult
from app.services.pdf_extractor import ExtractedContent
from app.storage.local import LocalStorageBackend
from app.utils.hashing import hash_api_key

REPO = Path(__file__).resolve().parents[2]
DATABASE_URL = os.environ.get("DATABASE_URL", "")
SECRET_TEXT = "PRIVATE-DOCUMENT-TEXT"

pytestmark = [
    pytest.mark.pg,
    pytest.mark.skipif(
        not DATABASE_URL.startswith("postgresql+asyncpg"),
        reason="requires a PostgreSQL/pgvector DATABASE_URL (CI pgvector service)",
    ),
]

OWNED_TABLES = (
    "documents",
    "extraction_jobs",
    "extracted_records",
    "content_embeddings",
    "validation_errors",
    "corrections",
    "feedback",
)


@pytest_asyncio.fixture
async def engine():
    """A scratch database built by the real migrations, dropped afterwards."""
    base = DATABASE_URL.rsplit("/", 1)[0]
    name = f"docextract_test_delete_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
            cwd=str(REPO),
            env={**os.environ, "DATABASE_URL": f"{base}/{name}"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        assert proc.returncode == 0, out.decode()
        scratch = create_async_engine(f"{base}/{name}", poolclass=NullPool)
        yield scratch
        await scratch.dispose()
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        await admin.dispose()


async def _sql(engine, statement: str, **params):
    async with engine.begin() as conn:
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else []


async def _counts(engine) -> dict[str, int]:
    return {t: (await _sql(engine, f"SELECT count(*) FROM {t}"))[0][0] for t in OWNED_TABLES}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_local_path", str(tmp_path))
    return LocalStorageBackend()


@pytest_asyncio.fixture
async def client(engine, storage, test_redis):
    from app.main import create_app

    app = create_app()

    async def real_db():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    async def real_storage():
        return storage

    async def fake_redis():
        return test_redis

    app.dependency_overrides[get_db] = real_db
    app.dependency_overrides[get_redis] = fake_redis
    app.dependency_overrides[get_storage] = real_storage

    key = f"dex_delete_{uuid.uuid4().hex}"
    await _sql(
        engine,
        "INSERT INTO api_keys (id, name, role, key_hash, is_active, rate_limit_per_minute) "
        "VALUES (:id, 'delete-test', 'operator', :hash, true, 1000)",
        id=uuid.uuid4(),
        hash=hash_api_key(key),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        headers={"X-API-Key": key},
    ) as http:
        yield http


async def _upload(engine, storage, path: str | None = None, status: str = "queued") -> dict:
    """An uploaded document with its file and job, not yet processed."""
    ids = {"doc": uuid.uuid4(), "job": uuid.uuid4()}
    ids["path"] = path or f"documents/{ids['doc']}/invoice.pdf"
    await storage.upload(ids["path"], b"%PDF-1.4 test")
    await _sql(
        engine,
        "INSERT INTO documents (id, original_filename, stored_path, file_size_bytes, "
        "mime_type, sha256_hash) VALUES (:doc, 'invoice.pdf', :path, 13, "
        "'application/pdf', :sha)",
        doc=ids["doc"],
        path=ids["path"],
        sha="a" * 64,
    )
    await _sql(
        engine,
        "INSERT INTO extraction_jobs (id, document_id, status) VALUES (:job, :doc, :status)",
        job=ids["job"],
        doc=ids["doc"],
        status=status,
    )
    return ids


async def _add_results(conn, ids: dict, embeddings: int = 1) -> None:
    """Every row the worker and a reviewer write for one processed document."""
    ids["record"] = uuid.uuid4()
    await conn.execute(
        text(
            "INSERT INTO extracted_records (id, job_id, document_id, document_type, "
            "extracted_data, raw_text, confidence_score, validation_status) VALUES "
            "(:record, :job, :doc, 'invoice', '{}', :raw, 0.9, 'corrected')"
        ),
        {"record": ids["record"], "job": ids["job"], "doc": ids["doc"], "raw": SECRET_TEXT},
    )
    # A schema that indexes whole documents allows one row per (record, chunk_index).
    chunked = "chunk_index" in DocumentEmbedding.__table__.columns
    column, value = (", chunk_index", ", :chunk") if chunked else ("", "")
    for chunk in range(embeddings):
        await conn.execute(
            text(
                f"INSERT INTO content_embeddings (id, record_id, content_text, embedding{column}) "
                f"VALUES (:id, :record, :body, CAST(:vector AS vector){value})"
            ),
            {
                "id": uuid.uuid4(),
                "record": ids["record"],
                "body": SECRET_TEXT,
                "vector": str([1.0] + [0.0] * 767),
                **({"chunk": chunk} if chunked else {}),
            },
        )
    statements = (
        "INSERT INTO validation_errors (id, record_id, field_name, rule_name, severity, "
        "message) VALUES (gen_random_uuid(), :record, 'total', 'rule', 'error', 'bad')",
        "INSERT INTO corrections (id, record_id, doc_type, original_data) VALUES "
        "(CAST(gen_random_uuid() AS text), CAST(CAST(:record AS uuid) AS text), 'invoice', '{}')",
        # Callers type this id themselves, so the case is not fixed.
        "INSERT INTO feedback (record_id, rating) VALUES "
        "(upper(CAST(CAST(:record AS uuid) AS text)), 'negative')",
    )
    for statement in statements:
        await conn.execute(text(statement), {"record": ids["record"]})
    await conn.execute(
        text(
            "INSERT INTO eval_log (id, job_id, completeness, field_accuracy, "
            "hallucination_absence, format_compliance, composite) VALUES "
            "(gen_random_uuid(), :job, 5, 5, 5, 5, 1.0)"
        ),
        {"job": ids["job"]},
    )
    await conn.execute(
        text(
            "INSERT INTO audit_logs (entity_type, entity_id, action) "
            "VALUES ('record', :record, 'record.created')"
        ),
        {"record": ids["record"]},
    )


async def _processed(engine, storage, embeddings: int = 1, path: str | None = None) -> dict:
    ids = await _upload(engine, storage, path=path, status="completed")
    async with engine.begin() as conn:
        await _add_results(conn, ids, embeddings)
    return ids


def _file(storage, ids: dict) -> Path:
    return storage.base_path / ids["path"]


async def _delete(client, document_id):
    return await client.delete(f"/api/v1/documents/{document_id}")


async def test_processed_document_is_removed_with_its_rows_and_file(client, engine, storage):
    other = await _processed(engine, storage)
    kept = await _counts(engine)
    ids = await _processed(engine, storage)

    response = await _delete(client, ids["doc"])

    assert response.status_code == 204, response.text
    assert await _counts(engine) == kept
    assert not _file(storage, ids).exists()
    assert _file(storage, other).exists()
    # History that outlives the document: scores lose the job link, audit rows stay.
    links = await _sql(engine, "SELECT job_id FROM eval_log")
    assert sorted(links, key=str) == sorted([(other["job"],), (None,)], key=str)
    assert (await _sql(engine, "SELECT count(*) FROM audit_logs"))[0][0] == 2


async def test_record_with_many_embeddings_is_removed(client, engine, storage):
    # Indexing whole documents stores several rows per record.
    await _sql(
        engine,
        "ALTER TABLE content_embeddings "
        "DROP CONSTRAINT IF EXISTS content_embeddings_record_id_key",
    )
    ids = await _processed(engine, storage, embeddings=3)

    response = await _delete(client, ids["doc"])

    assert response.status_code == 204, response.text
    assert set((await _counts(engine)).values()) == {0}


@pytest.mark.parametrize(
    "trigger",
    [
        "CREATE TRIGGER fail_delete BEFORE DELETE ON documents "
        "FOR EACH ROW EXECUTE FUNCTION fail_delete()",
        # Fails only at COMMIT, after every DELETE has run.
        "CREATE CONSTRAINT TRIGGER fail_delete AFTER DELETE ON documents "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_delete()",
    ],
    ids=["statement", "commit"],
)
async def test_database_failure_keeps_file_and_rows(client, engine, storage, trigger):
    ids = await _processed(engine, storage)
    before = await _counts(engine)
    await _sql(
        engine,
        "CREATE FUNCTION fail_delete() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'injected failure'; END $$",
    )
    await _sql(engine, trigger)

    response = await _delete(client, ids["doc"])

    assert response.status_code == 500
    assert await _counts(engine) == before
    assert _file(storage, ids).exists()


async def test_file_delete_failure_still_reports_the_delete(
    client, engine, storage, monkeypatch, caplog
):
    ids = await _processed(engine, storage)

    async def broken_delete(key: str) -> bool:
        raise OSError("storage is read only")

    monkeypatch.setattr(storage, "delete", broken_delete)

    with caplog.at_level(logging.DEBUG, logger="app.api.documents"):
        response = await _delete(client, ids["doc"])

    assert response.status_code == 204, response.text
    assert set((await _counts(engine)).values()) == {0}
    assert ids["path"] in caplog.text
    assert SECRET_TEXT not in caplog.text


async def test_shared_file_stays_until_the_last_document_is_deleted(client, engine, storage):
    path = "documents/shared/invoice.pdf"
    first = await _processed(engine, storage, path=path)
    second = await _processed(engine, storage, path=path)

    assert (await _delete(client, first["doc"])).status_code == 204
    assert _file(storage, second).exists()

    assert (await _delete(client, second["doc"])).status_code == 204
    assert not _file(storage, second).exists()


async def test_unknown_malformed_and_repeated_ids_are_not_found(client, engine, storage):
    ids = await _processed(engine, storage)

    assert (await _delete(client, uuid.uuid4())).status_code == 404
    assert (await _delete(client, "not-a-uuid")).status_code == 404
    assert _file(storage, ids).exists()
    assert (await _delete(client, ids["doc"])).status_code == 204
    assert (await _delete(client, ids["doc"])).status_code == 404


async def test_document_held_by_the_worker_is_refused_then_deletable(client, engine, storage):
    """The worker locks the job row while it writes a stage and while it stores the record."""
    ids = await _upload(engine, storage)

    async with engine.connect() as worker:
        run = await worker.begin()
        await worker.execute(
            text("SELECT id FROM extraction_jobs WHERE id = :job FOR UPDATE"), {"job": ids["job"]}
        )
        during = await asyncio.wait_for(_delete(client, ids["doc"]), timeout=10)
        assert during.status_code == 409, during.text
        assert _file(storage, ids).exists()

        await _add_results(worker, ids)
        await run.commit()

    assert (await _delete(client, ids["doc"])).status_code == 204
    assert set((await _counts(engine)).values()) == {0}


def _fake_models(monkeypatch, engine, storage) -> None:
    """Run the real pipeline on the scratch database with no parser or model calls."""

    # By module object: another test drops the `worker` package from sys.modules,
    # so a dotted-string target would not resolve.
    tasks = importlib.import_module("worker.tasks")

    async def fake_storage():
        return storage

    async def classify(*args, **kwargs):
        return ClassificationResult(doc_type="unknown", confidence=0.9, reasoning="test")

    async def extract(*args, **kwargs):
        return ExtractionResult(data={}, confidence=0.9)

    async def embed(*args, **kwargs):
        return [1.0] + [0.0] * 767

    monkeypatch.setattr(
        tasks, "AsyncSessionLocal", lambda: AsyncSession(engine, expire_on_commit=False)
    )
    monkeypatch.setattr(
        tasks,
        "run_parse_subprocess",
        lambda *args, **kwargs: ExtractedContent(text=SECRET_TEXT),
    )
    monkeypatch.setattr("app.dependencies.get_storage", fake_storage)
    monkeypatch.setattr("app.services.classifier.classify", classify)
    monkeypatch.setattr("app.services.claude_extractor.extract", extract)
    monkeypatch.setattr("app.services.embedder.embed", embed)

    async def embed_batch(texts, db=None, deadline=None):
        return [[1.0] + [0.0] * 767 for _ in texts]

    monkeypatch.setattr("app.services.embedder.embed_batch", embed_batch)
    monkeypatch.setattr(settings, "llm_judge_enabled", False)


@pytest.mark.parametrize(
    "stage",
    [
        JobStatus.PREPROCESSING,
        JobStatus.EXTRACTING_TEXT,
        JobStatus.CLASSIFYING,
        JobStatus.EXTRACTING_DATA,
        JobStatus.VALIDATING,
        JobStatus.EMBEDDING,
    ],
    ids=lambda stage: stage.value,
)
async def test_delete_during_processing_is_refused_at_every_stage(
    client, engine, storage, test_redis, monkeypatch, stage
):
    process_document = importlib.import_module("worker.tasks").process_document
    events = importlib.import_module("worker.events")

    ids = await _upload(engine, storage)
    _fake_models(monkeypatch, engine, storage)
    reached, resume = asyncio.Event(), asyncio.Event()

    async def pause_at_stage(redis, job_id, event):
        # Published after the stage is committed: only the job lock is held here.
        if event["status"] == stage.value:
            reached.set()
            await resume.wait()

    monkeypatch.setattr(events, "publish_event", pause_at_stage)
    run = asyncio.create_task(process_document({"redis": test_redis}, str(ids["job"])))
    try:
        await asyncio.wait_for(reached.wait(), timeout=10)
        # A delete that waits on the worker's locks fails here instead of hanging.
        during = await asyncio.wait_for(_delete(client, ids["doc"]), timeout=5)
        assert during.status_code == 409, during.text
        assert _file(storage, ids).exists()
    finally:
        resume.set()
        result = await asyncio.wait_for(run, timeout=10)

    assert result["status"] == JobStatus.NEEDS_REVIEW.value, result
    assert (await _delete(client, ids["doc"])).status_code == 204
    assert set((await _counts(engine)).values()) == {0}


async def test_simultaneous_deletes_give_one_success_and_the_rest_not_found(
    client, engine, storage
):
    ids = await _processed(engine, storage)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )

    async with engine.connect() as holder:
        hold = await holder.begin()
        # Stops the first delete part way, so that the others arrive while it runs.
        await holder.execute(
            text("SELECT id FROM extracted_records WHERE id = :record FOR UPDATE"),
            {"record": ids["record"]},
        )
        deletes = [asyncio.create_task(_delete(client, ids["doc"])) for _ in range(5)]
        for _ in range(100):
            if (await _sql(engine, waiting))[0][0] == len(deletes):
                break
            await asyncio.sleep(0.05)
        assert (await _sql(engine, waiting))[0][0] == len(deletes)
        await hold.rollback()
        responses = await asyncio.wait_for(asyncio.gather(*deletes), timeout=10)

    assert sorted(r.status_code for r in responses) == [204, 404, 404, 404, 404]
    assert set((await _counts(engine)).values()) == {0}


def _spellings(record_id: uuid.UUID) -> list[str]:
    """Ways a caller can write one record id."""
    plain = str(record_id)
    return [
        plain,
        plain.upper(),
        record_id.hex,
        record_id.hex.upper(),
        f"{{{plain}}}",
        f"urn:uuid:{plain}",
        f"  {plain}  ",
        f"\t{plain}\r\n",
        f" {{{record_id.hex.upper()}}} ",
    ]


async def test_feedback_and_corrections_go_whatever_the_spelling_of_the_id(
    client, engine, storage
):
    ids = await _processed(engine, storage)
    record = ids["record"]
    other_digit = "0" if record.hex[-1] != "0" else "1"
    unrelated = [
        str(uuid.uuid4()),
        str(record)[:-1] + other_digit,  # one digit differs
        record.hex[:-1],  # one digit short
        f"{record}0",  # one digit long
        f"x{record}",
        f"not {record}",
    ]
    for record_id in _spellings(record) + unrelated:
        sent = await client.post(
            "/api/v1/feedback",
            json={"record_id": record_id, "rating": "negative", "comment": "note"},
        )
        assert sent.status_code == 200, sent.text
        await _sql(
            engine,
            "INSERT INTO corrections (id, record_id, doc_type) VALUES "
            "(CAST(gen_random_uuid() AS text), :record, 'invoice')",
            record=record_id,
        )

    assert (await _delete(client, ids["doc"])).status_code == 204

    for table in ("feedback", "corrections"):
        left = await _sql(engine, f"SELECT record_id FROM {table}")
        assert sorted(row[0] for row in left) == sorted(unrelated), table
