"""Search over documents indexed in several pieces, on PostgreSQL with pgvector (marker: pg).

The worker, the stored rows and the searches are the real code. The embedder is a word count,
so a query is near the text that shares its words.
"""

from __future__ import annotations

import os
import re
import uuid
import zlib
from contextlib import asynccontextmanager, nullcontext
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.database import Base
from app.models.document import Document
from app.models.embedding import DocumentEmbedding
from app.models.job import ExtractionJob
from app.models.record import ExtractedRecord
from app.services.rag_tools import RagTools
from tests.integration.test_pg_backend import _drop_scratch, _make_scratch, _run_alembic

DATABASE_URL = os.environ.get("DATABASE_URL", "")

pytestmark = [
    pytest.mark.pg,
    pytest.mark.skipif(
        not DATABASE_URL.startswith("postgresql"),
        reason="requires a PostgreSQL/pgvector DATABASE_URL (CI pgvector service)",
    ),
]

QUERY = "who is the escrow agent"
ANSWER = "The escrow agent is Halvorsen Trust."


def vector_of(content: str) -> list[float]:
    vector = [0.0] * 768
    for word in re.findall(r"\w+", content.lower()):
        vector[zlib.crc32(word.encode()) % 768] += 1.0
    return vector


@pytest.fixture(autouse=True)
def embedder(monkeypatch):
    async def embed(content, db=None):
        return vector_of(content)

    async def embed_batch(contents, db=None, deadline=None):
        return [vector_of(content) for content in contents]

    monkeypatch.setattr("app.services.embedder.embed", embed)
    monkeypatch.setattr("app.services.embedder.embed_batch", embed_batch)


class Library:
    """Documents of one test. All of them are deleted when it ends."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.document_ids: list[uuid.UUID] = []

    async def _job(self) -> ExtractionJob:
        document_id = uuid.uuid4()
        self.document_ids.append(document_id)
        self.db.add(
            Document(
                id=document_id,
                original_filename="a.txt",
                stored_path="a.txt",
                file_size_bytes=1,
                mime_type="text/plain",
                sha256_hash=uuid.uuid4().hex,
            )
        )
        await self.db.flush()
        job = ExtractionJob(id=uuid.uuid4(), document_id=document_id, status="queued")
        self.db.add(job)
        await self.db.commit()
        return job

    async def upload(
        self, content: str, real_parser: bool = False, tables: list[dict] | None = None
    ) -> str:
        """Index *content* with the worker. Returns the document id."""
        from app.services.classifier import ClassificationResult
        from app.services.claude_extractor import ExtractionResult
        from app.services.pdf_extractor import ExtractedContent
        from worker.tasks import _process

        job = await self._job()
        storage = AsyncMock()
        storage.download.return_value = content.encode()
        parser = patch(
            "worker.tasks.run_parse_subprocess",
            return_value=ExtractedContent(
                text=content, metadata={}, page_count=1, tables=tables or []
            ),
        )
        with (
            patch("app.dependencies.get_storage", AsyncMock(return_value=storage)),
            patch("app.utils.mime.detect_mime_type", return_value="text/plain"),
            nullcontext() if real_parser else parser,
            patch(
                "app.services.classifier.classify",
                AsyncMock(return_value=ClassificationResult("invoice", 0.95, "")),
            ),
            patch(
                "app.services.claude_extractor.extract",
                AsyncMock(return_value=ExtractionResult(data={}, confidence=0.95)),
            ),
            patch("worker.events.publish_event", AsyncMock()),
        ):
            await _process(self.db, AsyncMock(), str(job.id))
        return str(job.document_id)

    async def add_old(self, content: str) -> str:
        """Store a document the way it was indexed before: one row, first 2,000 characters."""
        job = await self._job()
        record_id = uuid.uuid4()
        self.db.add(
            ExtractedRecord(
                id=record_id,
                job_id=job.id,
                document_id=job.document_id,
                document_type="invoice",
                extracted_data={},
                raw_text=content[:5000],
                confidence_score=0.9,
            )
        )
        await self.db.flush()
        self.db.add(
            DocumentEmbedding(
                record_id=record_id,
                content_text=content[:2000],
                embedding=vector_of(content[:2000]),
            )
        )
        await self.db.commit()
        return str(job.document_id)

    async def rows_of(self, document_id: str) -> int:
        return await self.db.scalar(
            select(func.count())
            .select_from(DocumentEmbedding)
            .join(ExtractedRecord, ExtractedRecord.id == DocumentEmbedding.record_id)
            .where(ExtractedRecord.document_id == uuid.UUID(document_id))
        )


@asynccontextmanager
async def library():
    engine = create_async_engine(DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        await conn.run_sync(Base.metadata.create_all)
    db = AsyncSession(engine, expire_on_commit=False)
    shelf = Library(db)
    try:
        yield shelf
    finally:
        await db.rollback()
        for document_id in shelf.document_ids:
            await db.execute(
                text("DELETE FROM extraction_jobs WHERE document_id = :id"), {"id": document_id}
            )
            await db.execute(text("DELETE FROM documents WHERE id = :id"), {"id": document_id})
        await db.commit()
        await db.close()
        await engine.dispose()


def filler(length: int, topic: str) -> str:
    sentence = f"This paragraph is about {topic} and says nothing else of interest. "
    return (sentence * (length // len(sentence) + 1))[:length]


async def test_an_answer_past_character_2000_is_found_and_returned():
    async with library() as shelf:
        long = await shelf.upload(f"{filler(9000, 'gardens')} {ANSWER} {filler(3000, 'boats')}")
        for topic in ("gardens", "boats", "trains"):
            await shelf.upload(filler(9000, topic))

        for search in ("search_vectors", "search_hybrid"):
            results = await getattr(RagTools(db=shelf.db), search)(QUERY, top_k=3)

            assert results[0].doc_id == long, search
            assert ANSWER in results[0].content, search


async def test_a_document_with_nul_characters_is_stored():
    async with library() as shelf:
        content = f"a\x00 {filler(9000, 'gardens')} {ANSWER}\x00 {filler(3000, 'boats')}"

        document_id = await shelf.upload(content)

        assert await shelf.rows_of(document_id) > 1
        (result,) = await RagTools(db=shelf.db).search_vectors(
            QUERY, top_k=1, doc_ids=[document_id]
        )
        assert ANSWER in result.content


async def test_a_document_with_nul_characters_in_its_tables_is_stored():
    async with library() as shelf:
        table = {"headers": ["na\x00me"], "rows": [["Hal\x00vorsen", None]], "page\x00": 1}

        document_id = await shelf.upload(ANSWER, tables=[table])

        stored = await shelf.db.scalar(
            select(ExtractedRecord.extracted_data).where(
                ExtractedRecord.document_id == uuid.UUID(document_id)
            )
        )
        assert stored["tables"] == [{"headers": ["name"], "rows": [["Halvorsen", None]], "page": 1}]


async def test_a_document_of_360_000_characters_is_parsed_and_searchable_to_the_end():
    """The real parser and worker. Only the model calls are faked."""
    async with library() as shelf:
        content = f"{filler(355_000, 'gardens')} {ANSWER}"

        document_id = await shelf.upload(content, real_parser=True)

        assert 190 < await shelf.rows_of(document_id) <= 200
        job = await shelf.db.scalar(
            select(ExtractionJob).where(ExtractionJob.document_id == uuid.UUID(document_id))
        )
        assert "characters" not in job.stage_detail  # nothing was left out
        (result,) = await RagTools(db=shelf.db).search_vectors(
            QUERY, top_k=1, doc_ids=[document_id]
        )
        assert ANSWER in result.content


async def test_a_long_document_is_one_result_and_does_not_push_others_out():
    async with library() as shelf:
        # Every piece of the long document is nearer to the query than the short one.
        long = await shelf.upload(f"{ANSWER} " * 5000)
        short = await shelf.upload(f"{filler(300, 'boats')} {ANSWER}")
        assert await shelf.rows_of(long) > 50

        for search in ("search_vectors", "search_bm25", "search_hybrid"):
            results = await getattr(RagTools(db=shelf.db), search)(QUERY, top_k=2)

            if search != "search_bm25":  # it ignores words found in half the texts
                assert [r.doc_id for r in results] == [long, short], search
            assert len({r.doc_id for r in results}) == len(results), search


@pytest.mark.parametrize("mode", ["vector", "hybrid", "bm25"])
async def test_the_search_route_lists_a_record_once(mode):
    from app.api.records import search_records

    async with library() as shelf:
        long = await shelf.upload(f"{ANSWER} " * 5000)
        short = await shelf.upload(f"{filler(300, 'boats')} {ANSWER}")
        for topic in ("gardens", "trains", "clouds"):
            await shelf.upload(filler(300, topic))

        found = await search_records(q=QUERY, limit=2, mode=mode, db=shelf.db, api_key=None)

        assert sorted(item["record"].document_id for item in found) == sorted([long, short])


async def test_a_document_scope_reaches_a_record_far_down_the_ranking():
    async with library() as shelf:
        for _ in range(3):
            await shelf.upload(f"{ANSWER} " * 1000)
        wanted = await shelf.upload(filler(5000, "boats"))

        (result,) = await RagTools(db=shelf.db).search_vectors(QUERY, top_k=1, doc_ids=[wanted])

        assert result.doc_id == wanted


async def test_a_document_indexed_the_old_way_is_still_found():
    async with library() as shelf:
        old = await shelf.add_old(f"{filler(1500, 'boats')} {ANSWER}")
        new = await shelf.upload(f"{filler(9000, 'gardens')} {ANSWER}")
        for topic in ("gardens", "boats", "trains"):
            await shelf.upload(filler(4000, topic))

        for search in ("search_vectors", "search_hybrid"):
            results = await getattr(RagTools(db=shelf.db), search)(QUERY, top_k=2)

            assert {r.doc_id for r in results} == {old, new}, search
            assert all(ANSWER in r.content for r in results), search


async def test_a_piece_is_stored_once_and_goes_with_its_record():
    async with library() as shelf:
        document_id = await shelf.upload(filler(9000, "boats"))
        assert await shelf.rows_of(document_id) > 1
        record_id = await shelf.db.scalar(
            select(ExtractedRecord.id).where(ExtractedRecord.document_id == uuid.UUID(document_id))
        )
        shelf.db.add(
            DocumentEmbedding(
                record_id=record_id,
                chunk_index=0,
                content_text="again",
                embedding=vector_of("again"),
            )
        )
        with pytest.raises(IntegrityError):
            await shelf.db.flush()
        await shelf.db.rollback()

        record = await shelf.db.get(ExtractedRecord, record_id)
        await shelf.db.delete(record)
        await shelf.db.commit()

        assert await shelf.rows_of(document_id) == 0


async def test_migration_keeps_old_rows_and_can_be_undone():
    """016 on a database that already holds a document, down to 015, and up again."""
    if not DATABASE_URL.startswith("postgresql+asyncpg"):
        pytest.skip("needs an asyncpg DATABASE_URL")
    base = DATABASE_URL.rsplit("/", 1)[0]
    name = "docextract_test_alembic_016"
    url = f"{base}/{name}"
    before, after = "015_validation_status_default", "016_embedding_chunks"

    await _make_scratch(f"{base}/postgres", name)
    engine = create_async_engine(url, poolclass=NullPool)

    async def run(sql: str, **values):
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), values)
            return result.all() if result.returns_rows else []

    async def add_row(content: str, index: int | None = None):
        column, value = (", chunk_index", ", :index") if index is not None else ("", "")
        await run(
            f"INSERT INTO content_embeddings (record_id, content_text, embedding{column}) "
            f"VALUES (:record, :content, CAST(:vector AS vector){value})",
            record=record_id,
            content=content,
            vector=str(vector_of(content)),
            **({"index": index} if index is not None else {}),
        )

    async def rows() -> list[str]:
        return [
            r[0]
            for r in await run("SELECT content_text FROM content_embeddings ORDER BY content_text")
        ]

    try:
        await _run_alembic(url, "upgrade", before)
        document_id, job_id, record_id = (uuid.uuid4() for _ in range(3))
        await run(
            "INSERT INTO documents (id, original_filename, stored_path, file_size_bytes, "
            "mime_type, sha256_hash) VALUES (:id, 'a', 'a', 1, 'text/plain', 'a')",
            id=document_id,
        )
        await run(
            "INSERT INTO extraction_jobs (id, document_id) VALUES (:id, :document)",
            id=job_id,
            document=document_id,
        )
        await run(
            "INSERT INTO extracted_records (id, job_id, document_id, document_type, "
            "extracted_data, confidence_score) VALUES (:id, :job, :document, 'invoice', '{}', 0.9)",
            id=record_id,
            job=job_id,
            document=document_id,
        )
        await add_row(f"a {ANSWER}")

        await _run_alembic(url, "upgrade", after)
        assert await run("SELECT chunk_index FROM content_embeddings") == [(0,)]
        await add_row("b second piece", index=1)
        with pytest.raises(IntegrityError):
            await add_row("a second piece 0 for the record")
        async with AsyncSession(engine) as db:
            (result,) = await RagTools(db=db).search_vectors(QUERY)
            assert ANSWER in result.content

        await _run_alembic(url, "downgrade", before)
        assert await rows() == [f"a {ANSWER}"]
        with pytest.raises(IntegrityError):
            await add_row("c a second row for the record")

        await _run_alembic(url, "upgrade", "head")
        assert await rows() == [f"a {ANSWER}"]
    finally:
        await engine.dispose()
        await _drop_scratch(f"{base}/postgres", name)
