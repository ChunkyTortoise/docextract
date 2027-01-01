"""The whole document is indexed for vector search, in redacted pieces."""

from __future__ import annotations

import math
import re
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arq import Retry
from sqlalchemy import select

from app.config import settings
from app.services import embedder
from app.services.agentic_rag import AgenticRAG
from app.services.rag_tools import RagTools, SearchResult, fuse_by_record

SSN = "123-45-6789"


def words(count: int, start: int = 0) -> str:
    """*count* different words, so a missing piece of text shows up as missing words."""
    return " ".join(f"w{start + i}x" for i in range(count))


class Provider:
    """The Gemini client: one vector for each text, or the error queued for that call."""

    def __init__(self, *errors: Exception | None) -> None:
        self.errors = list(errors)
        self.calls: list[list[str]] = []
        self.aio = SimpleNamespace(models=SimpleNamespace(embed_content=self.embed_content))

    async def embed_content(self, *, model, contents, config):
        texts = [c if isinstance(c, str) else c.parts[0].text for c in contents]
        self.calls.append(texts)
        error = self.errors.pop(0) if self.errors else None
        if error:
            raise error
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * 768) for _ in texts])

    @property
    def texts(self) -> list[str]:
        return [text for call in self.calls for text in call]


@pytest.fixture
def provider(monkeypatch) -> Provider:
    fake = Provider()
    monkeypatch.setattr(embedder, "_get_client", lambda: fake)
    return fake


@pytest.fixture
async def run_job(db_session, monkeypatch):
    """Runs the real worker on one text file. Returns the job, its record and its index rows."""
    from app.models.document import Document
    from app.models.embedding import DocumentEmbedding
    from app.models.job import ExtractionJob
    from app.models.record import ExtractedRecord
    from app.services.classifier import ClassificationResult
    from app.services.claude_extractor import ExtractionResult
    from app.services.pdf_extractor import ExtractedContent
    from app.services.validator import ValidationResult
    from worker import tasks

    document_id, job_id = str(uuid.uuid4()), str(uuid.uuid4())
    db_session.add(
        Document(
            id=document_id,
            original_filename="long.txt",
            stored_path="long.txt",
            mime_type="text/plain",
            file_size_bytes=1,
            sha256_hash=uuid.uuid4().hex,
        )
    )
    db_session.add(ExtractionJob(id=job_id, document_id=document_id, status="queued"))
    await db_session.commit()

    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=db_session)

    async def leave(*_exc):
        await db_session.rollback()  # closing a session drops what was not committed
        return False

    session.__aexit__ = AsyncMock(side_effect=leave)
    monkeypatch.setattr(tasks, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(tasks, "_start_task_span", lambda job_id: None)

    async def run(text: str, job_try: int = 1):
        with (
            patch("app.dependencies.get_storage", AsyncMock()),
            patch("app.utils.mime.detect_mime_type", return_value="text/plain"),
            patch.object(
                tasks,
                "run_parse_subprocess",
                return_value=ExtractedContent(text=text, metadata={}, page_count=1),
            ),
            patch(
                "app.services.classifier.classify",
                AsyncMock(return_value=ClassificationResult("invoice", 0.95, "")),
            ),
            patch(
                "app.services.claude_extractor.extract",
                AsyncMock(return_value=ExtractionResult(data={}, confidence=0.95)),
            ),
            patch(
                "app.services.validator.validate",
                return_value=ValidationResult(is_valid=True, confidence=0.95),
            ),
            patch("worker.events.publish_event", AsyncMock()),
        ):
            await tasks.process_document({"redis": AsyncMock(), "job_try": job_try}, job_id)
        return await stored()

    async def stored():
        job = (
            await db_session.execute(select(ExtractionJob).where(ExtractionJob.id == job_id))
        ).scalar_one()
        record = (
            await db_session.execute(
                select(ExtractedRecord).where(ExtractedRecord.job_id == job_id)
            )
        ).scalar_one_or_none()
        rows = (await db_session.execute(select(DocumentEmbedding))).scalars().all()
        return job, record, rows

    run.stored = stored
    return run


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


async def test_every_word_of_a_long_document_is_embedded_and_stored(run_job, provider):
    text = words(3000)

    _, record, rows = await run_job(text)

    stored = " ".join(row.content_text for row in rows)
    assert set(text.split()) == set(stored.split())
    title = " ".join(f"w{i}x" for i in range(32))  # 150 characters, cut at a word
    assert len(title) <= 150 < len(f"{title} w32x")
    assert sorted(provider.texts) == sorted(
        f"title: {title} | text: {row.content_text}" for row in rows
    )
    assert {str(row.record_id) for row in rows} == {str(record.id)}
    assert sorted(row.chunk_index for row in rows) == list(range(len(rows)))


async def test_a_short_document_is_one_piece_with_its_text_unchanged(run_job, provider):
    text = "Invoice #12345\n\n  Total: $500.00\n"

    _, _, rows = await run_job(text)

    assert [row.content_text for row in rows] == [text]
    assert provider.calls == [[f"title: Invoice #12345 Total: $500.00 | text: {text}"]]


# 1,990 and 4,990 put the number across the old cuts at 2,000 and 5,000 characters. The others
# move it over the edges of the pieces, whatever their size is.
@pytest.mark.parametrize("position", [1990, 1995, 4990, 9000, *range(3560, 4100, 60)])
async def test_a_number_is_redacted_wherever_it_stands(run_job, provider, monkeypatch, position):
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)
    filler = "lorem ipsum " * 1000
    text = f"{filler[:position]} {SSN} {filler[position:]}"

    _, record, rows = await run_job(text)

    kept = [row.content_text for row in rows] + provider.texts + [record.raw_text]
    assert not [t for t in kept if re.search(r"\d", t)]
    assert any("[SSN]" in row.content_text for row in rows)


# The card number stands across the end of the title. Cut first, half of it would be left, and
# half a number is not recognized.
@pytest.mark.parametrize(
    ("position", "number"), [(0, SSN), (100, SSN), (135, "4111 1111 1111 1111")]
)
async def test_the_title_is_taken_from_the_redacted_text(
    run_job, provider, monkeypatch, position, number
):
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)
    filler = "lorem ipsum " * 1000

    _, _, rows = await run_job(f"{filler[:position]} {number} {filler[position:]}")

    assert len(rows) > 1 and len(provider.texts) == len(rows)
    for sent in provider.texts:
        title = sent.removeprefix("title: ").split(" | text: ")[0]
        assert title and not re.search(r"\d", title)


async def test_the_file_name_is_neither_embedded_nor_stored_with_a_piece(run_job, provider):
    _, _, rows = await run_job(words(3000))

    assert not [t for t in provider.texts + [r.content_text for r in rows] if "long.txt" in t]


async def test_the_title_does_not_cut_the_end_of_a_full_piece(run_job, provider):
    text = "x" * 9000  # no space to cut at, so title and pieces have their full length

    _, _, rows = await run_job(text)

    assert max(len(row.content_text) for row in rows) == 2000
    assert sorted(provider.texts) == sorted(
        f"title: {'x' * 150} | text: {row.content_text}" for row in rows
    )


# PostgreSQL refuses a NUL in text, which would fail the job after the model calls.
@pytest.mark.parametrize("position", [100, 9000])
async def test_a_nul_character_is_removed_wherever_it_stands(run_job, provider, position):
    text = words(3000)

    job, record, rows = await run_job(f"{text[:position]}\x00{text[position:]}")

    assert job.status == "completed", job.error_message
    kept = [row.content_text for row in rows] + provider.texts + [record.raw_text]
    assert not [t for t in kept if "\x00" in t]
    assert set(text.split()) == set(" ".join(row.content_text for row in rows).split())


async def test_a_number_split_by_a_nul_is_redacted(run_job, provider, monkeypatch):
    monkeypatch.setattr(settings, "pii_redaction_enabled", True)

    _, record, rows = await run_job(f"{words(1500)} 123-45\x00-6789")

    kept = [row.content_text for row in rows] + provider.texts + [record.raw_text]
    assert not [t for t in kept if "6789" in t]


async def test_an_empty_document_makes_no_embedding_call(run_job, provider):
    job, record, rows = await run_job("  \n\n ")

    assert job.status == "completed", job.error_message
    assert record is not None
    assert rows == []
    assert provider.calls == []


async def test_a_very_long_document_stops_at_the_limit_and_says_so(run_job, provider):
    text = words(100_000)

    job, _, rows = await run_job(text)

    assert job.status == "completed", job.error_message
    assert len(rows) == settings.embedding_max_chunks == 200
    assert len(provider.calls) == 2
    last = max(rows, key=lambda row: row.chunk_index).content_text
    reach = text.index(last) + len(last)
    assert f"first {reach:,} of {len(text):,} characters" in job.stage_detail


async def test_a_document_within_the_limit_carries_no_note(run_job, provider):
    job, _, _ = await run_job(words(3000))

    assert job.stage_detail == "embedding"


async def test_a_call_that_fails_part_way_stores_nothing_and_the_retry_stores_each_piece_once(
    run_job, provider
):
    text = words(30_000)
    provider.errors = [None, ConnectionError("reset by peer")]

    with pytest.raises(Retry):
        await run_job(text)
    _, record, rows = await run_job.stored()
    assert record is None and rows == []
    assert len(provider.calls) == 2

    job, _, first = await run_job(text, job_try=2)
    assert job.status == "completed"
    indexes = sorted(row.chunk_index for row in first)
    assert indexes == list(range(len(first))) and len(first) > 100

    # The queue may deliver a finished job again.
    _, _, again = await run_job(text, job_try=3)
    assert sorted(row.chunk_index for row in again) == indexes
    assert len(provider.calls) == 4


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "title"),
    [
        ("  Lease\n\n between A\tand B ", "Lease between A and B"),
        ("x" * 150, "x" * 150),
        ("x" * 151, "x" * 150),
        ("a" * 100 + " " + "b" * 100, "a" * 100),
        # A PDF whose first pages are blank. The marker says nothing about the document.
        ("\n---PAGE 1---\n\n---PAGE 2---\nLease between A and B", "Lease between A and B"),
        ("\n---PAGE 1---\n", "none"),
    ],
)
def test_the_title_is_the_opening_of_the_text(text, title):
    from app.services.chunker import title_for_index

    assert title_for_index(text) == title


def test_pieces_fit_the_embedder_and_overlap():
    from app.services.chunker import split_for_index

    text = words(3000)
    pieces = split_for_index(text)

    assert max(map(len, pieces)) <= embedder.MAX_CHARS
    for before, after in zip(pieces, pieces[1:]):
        shared = text.index(before) + len(before) - text.index(after)
        assert 200 <= shared <= 220
        assert after.split()[0] in text.split()  # a word is never cut


@pytest.mark.parametrize("length", [1999, 2000, 2001, 3800, 3801, 12_345])
def test_text_without_spaces_is_covered_too(length):
    from app.services.chunker import split_for_index

    text = "".join(chr(0x4E00 + i % 20_000) for i in range(length))
    pieces = split_for_index(text)

    assert set("".join(pieces)) == set(text)
    assert max(map(len, pieces)) <= 2000
    assert len(pieces) <= math.ceil(length / 1800)


def test_a_long_run_after_a_few_words_does_not_multiply_the_pieces():
    from app.services.chunker import split_for_index

    text = "a b c d " * 30 + "x" * 20_000

    assert len(split_for_index(text)) <= 13


# ---------------------------------------------------------------------------
# Embedder
# ---------------------------------------------------------------------------


async def test_each_text_is_its_own_content_so_each_gets_its_own_vector(monkeypatch):
    """A safeguard: parts of one content would share a vector on gemini-embedding-2."""
    from google.genai import types

    client = MagicMock()
    client.aio.models.embed_content = AsyncMock(
        return_value=SimpleNamespace(embeddings=[SimpleNamespace(values=[0.0])] * 2)
    )
    monkeypatch.setattr(embedder, "_get_client", lambda: client)

    await embedder.embed_batch(["one", "two"])

    contents = client.aio.models.embed_content.call_args.kwargs["contents"]
    assert all(isinstance(c, types.Content) for c in contents)
    assert [c.parts[0].text for c in contents] == ["one", "two"]


async def test_a_missing_vector_is_an_error(monkeypatch):
    client = MagicMock()
    client.aio.models.embed_content = AsyncMock(
        return_value=SimpleNamespace(embeddings=[SimpleNamespace(values=[0.0])])
    )
    monkeypatch.setattr(embedder, "_get_client", lambda: client)

    with pytest.raises(ValueError, match="1 vector.* for 2 texts"):
        await embedder.embed_batch(["one", "two"])


def refused(details: str) -> Exception:
    """Gemini's answer when a quota is used up. The SDK puts the whole body in the text."""
    from google.genai import errors

    error = errors.ClientError.__new__(errors.ClientError)
    error.code = 429
    Exception.__init__(error, f"429 RESOURCE_EXHAUSTED. {details}")
    return error


PER_MINUTE = refused(
    "{'error': {'message': 'Quota exceeded for metric: embed_content_free_tier_tokens, "
    "limit: 30000. Please retry in 32.4s.', 'details': [{'retryDelay': '32s'}]}}"
)


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr("asyncio.sleep", sleep)
    return waited


async def test_a_job_waits_as_long_as_gemini_asks_and_finishes(run_job, provider, sleeps):
    provider.errors = [None, PER_MINUTE]

    job, _, rows = await run_job(words(30_000))

    assert job.status == "completed" and len(rows) > 100
    # The first request is not sent again, and the refused one is.
    assert len(provider.calls) == 3
    assert provider.calls[1] == provider.calls[2] != provider.calls[0]
    assert len(sleeps) == 1 and 32 <= sleeps[0] <= 34


async def test_a_job_does_not_wait_past_its_own_time_limit(
    run_job, provider, sleeps, monkeypatch
):
    """A job cut off by its timeout is not marked failed, and is later run and paid for again."""
    monkeypatch.setattr(settings, "job_timeout_seconds", 45)
    provider.errors = [PER_MINUTE]

    job, record, rows = await run_job("short text")

    assert sleeps == [] and len(provider.calls) == 1
    assert job.status == "failed" and "RESOURCE_EXHAUSTED" in job.error_message
    assert record is None and rows == []


async def test_waiting_for_the_rate_limit_has_an_end(provider, sleeps):
    provider.errors = [PER_MINUTE] * 20

    with pytest.raises(Exception, match="RESOURCE_EXHAUSTED"):
        await embedder.embed_batch(["one"])

    assert 0 < sum(sleeps) <= embedder.MAX_WAIT_SECONDS


async def test_the_wait_is_shared_by_all_requests_of_a_document(provider, sleeps):
    provider.errors = [PER_MINUTE, PER_MINUTE, None, PER_MINUTE, PER_MINUTE]

    with pytest.raises(Exception, match="RESOURCE_EXHAUSTED"):
        await embedder.embed_batch(["one"] * (embedder.MAX_BATCH + 1))

    assert sum(sleeps) <= embedder.MAX_WAIT_SECONDS


async def test_a_refusal_without_a_time_is_tried_again_later_each_time(provider, sleeps):
    provider.errors = [refused("{}"), refused("{}")]

    assert len(await embedder.embed_batch(["one"])) == 1
    assert 0 < sleeps[0] < sleeps[1]


@pytest.mark.parametrize(
    "error",
    [
        refused("{'quotaId': 'EmbedContentRequestsPerDayPerUser', 'retryDelay': '20s'}"),
        refused("{'retryDelay': '40000s'}"),
        ValueError("400 INVALID_ARGUMENT"),
    ],
    ids=["daily quota", "longer than the limit", "another error"],
)
async def test_an_error_that_waiting_cannot_fix_is_raised_at_once(provider, sleeps, error):
    provider.errors = [error]

    with pytest.raises(type(error)):
        await embedder.embed_batch(["one"])

    assert sleeps == [] and len(provider.calls) == 1


async def test_a_search_does_not_wait_for_the_rate_limit(provider, sleeps):
    provider.errors = [PER_MINUTE]

    with pytest.raises(Exception, match="RESOURCE_EXHAUSTED"):
        await embedder.embed("a question")

    assert sleeps == [] and len(provider.calls) == 1


def answered(code: int | None, status: str) -> Exception:
    """An error answer from Gemini, as the SDK's own class for that status code."""
    from google.genai import errors

    cls = errors.ServerError if code is None or code >= 500 else errors.ClientError
    error = cls.__new__(cls)
    error.code = code
    Exception.__init__(error, f"{code} {status}. {{}}")
    return error


@pytest.mark.parametrize(
    ("code", "status"), [(500, "INTERNAL"), (502, "BAD_GATEWAY"), (503, "UNAVAILABLE")]
)
async def test_a_server_error_is_sent_again_without_a_second_extraction(
    run_job, provider, sleeps, code, status
):
    provider.errors = [None, answered(code, status)]

    # A Retry, which would pay for the extraction again, would be raised out of run_job.
    job, record, rows = await run_job(words(30_000))

    assert job.status == "completed", job.error_message
    assert record is not None and len(rows) > 100
    assert len(provider.calls) == 3
    assert provider.calls[1] == provider.calls[2] != provider.calls[0]
    assert len(sleeps) == 1


async def test_a_server_error_that_stays_fails_the_job_after_a_few_tries(run_job, provider, sleeps):
    provider.errors = [answered(503, "UNAVAILABLE")] * 20

    job, record, rows = await run_job("short text")

    assert job.status == "failed" and "503 UNAVAILABLE" in job.error_message
    assert record is None and rows == []
    assert len(provider.calls) == 5
    assert sleeps == sorted(sleeps) and sum(sleeps) <= embedder.MAX_WAIT_SECONDS


async def test_a_server_error_is_not_waited_for_past_the_job_time_limit(
    run_job, provider, sleeps, monkeypatch
):
    monkeypatch.setattr(settings, "job_timeout_seconds", 31)
    provider.errors = [answered(503, "UNAVAILABLE")]

    job, _, _ = await run_job("short text")

    assert sleeps == [] and len(provider.calls) == 1
    assert job.status == "failed" and "503 UNAVAILABLE" in job.error_message


@pytest.mark.parametrize(("seconds_per_answer", "sent_again"), [(1, True), (60, False)])
async def test_a_request_is_sent_again_only_with_time_for_one_as_slow(
    provider, sleeps, monkeypatch, seconds_per_answer, sent_again
):
    """The next answer may take as long, and a job cut off by its timeout is paid for again."""
    now = 1000.0
    monkeypatch.setattr(embedder, "time", SimpleNamespace(monotonic=lambda: now))
    answer = provider.embed_content

    async def slow_answer(**request):
        nonlocal now
        now += seconds_per_answer
        return await answer(**request)

    provider.aio.models.embed_content = slow_answer
    provider.errors = [answered(504, "DEADLINE_EXCEEDED")]

    if sent_again:
        assert len(await embedder.embed_batch(["one"], deadline=now + 70)) == 1
    else:
        with pytest.raises(Exception, match="DEADLINE_EXCEEDED"):
            await embedder.embed_batch(["one"], deadline=now + 70)

    assert len(sleeps) == int(sent_again) and len(provider.calls) == 1 + int(sent_again)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (400, "INVALID_ARGUMENT"),
        (401, "UNAUTHENTICATED"),
        (403, "PERMISSION_DENIED"),
        (None, "NO_CODE"),
    ],
)
async def test_a_permanent_or_unnumbered_error_fails_the_job_at_once(
    run_job, provider, sleeps, code, status
):
    provider.errors = [answered(code, status)]

    job, record, _ = await run_job("short text")

    assert sleeps == [] and len(provider.calls) == 1
    assert job.status == "failed" and status in job.error_message
    assert record is None


async def test_a_search_does_not_wait_for_a_server_error(provider, sleeps):
    provider.errors = [answered(503, "UNAVAILABLE")]

    with pytest.raises(Exception, match="UNAVAILABLE"):
        await embedder.embed("a question")

    assert sleeps == [] and len(provider.calls) == 1


# ---------------------------------------------------------------------------
# From the search to the answer
# ---------------------------------------------------------------------------


def hit(content: str, record_id: str = "r") -> SearchResult:
    return SearchResult(doc_id="d", content=content, score=0.5, metadata={"record_id": record_id})


def test_two_passages_of_one_record_are_one_result_with_both():
    (result,) = fuse_by_record([hit("the opening"), hit("the answer")]).values()

    assert "the opening" in result.content and "the answer" in result.content


def test_a_result_keeps_its_three_newest_passages():
    passages = [f"passage {i}" for i in range(5)]
    fused: list[SearchResult] = []
    for passage in passages:  # the agent merges after every search
        fused = list(fuse_by_record([*fused, hit(passage)]).values())

    (result,) = fused
    assert [p for p in passages if p in result.content] == passages[2:]


def test_a_passage_found_again_is_not_repeated():
    def fuse(*results):
        return list(fuse_by_record(list(results)).values())

    first = fuse(hit("alpha"), hit("beta"))
    second = fuse(hit("beta"), hit("gamma"))

    (result,) = fuse(*first, *second)
    assert [result.content.count(p) for p in ("alpha", "beta", "gamma")] == [1, 1, 1]


async def test_keyword_search_returns_the_passage_that_matches():
    record = MagicMock(id="r", document_id="d", document_type="lease", confidence_score=0.9)
    record.raw_text = words(500) + " the escrow agent is Halvorsen Trust " + words(100, 500)
    others = [MagicMock(id=f"o{i}", document_id=f"o{i}", raw_text="lunch menu") for i in range(3)]
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalars.return_value.all.return_value = [record, *others]
    assert record.raw_text.index("Halvorsen") > 2000

    (result,) = await RagTools(db=db).search_bm25("who is the escrow agent")

    assert "Halvorsen" in result.content
    assert len(result.content) <= 2000


def test_question_words_do_not_choose_the_passage():
    from app.services.bm25 import best_passage

    # Only the first piece has the words of the question, only the last one what it asks about.
    text = f"what is the {words(900)} indemnity cap: 2 million. {words(100, 900)}"

    assert "indemnity cap" in best_passage("what is the indemnity cap", text)


@pytest.mark.parametrize("word", ["will", "can", "no"])
def test_a_word_that_can_name_something_chooses_the_passage(word):
    from app.services.bm25 import best_passage

    text = f"what is the {words(900)} {word} {words(100, 900)}"

    assert f" {word} " in best_passage(f"what is the {word}", text)


def test_a_question_of_only_function_words_still_picks_the_passage_that_has_them():
    from app.services.bm25 import best_passage

    text = f"{words(600)} what is the {words(100, 600)}"

    assert "what is the" in best_passage("what is the", text)


async def test_the_whole_passage_reaches_the_evaluate_and_answer_steps():
    passage = "x" * 1900 + " Halvorsen"
    agent = AgenticRAG(tools=MagicMock(), model_router=MagicMock())
    agent._call_llm = AsyncMock(return_value="ok")

    await agent._generate_answer("who?", [hit(passage)], models=["m"])

    assert passage in agent._call_llm.call_args.kwargs["user"]
    assert passage in agent._build_evaluate_prompt("who?", [hit(passage)])


async def test_the_whole_passage_reaches_the_synthesis_step():
    from app.services.multi_doc_synthesizer import MultiDocSynthesizer

    passage = "x" * 1900 + " Halvorsen"
    tools = MagicMock(search_vectors=AsyncMock(return_value=[hit(passage)]))
    synthesizer = MultiDocSynthesizer(tools=tools, model_router=MagicMock())
    synthesizer._call_llm = AsyncMock(return_value="NONE")

    await synthesizer.synthesize("who?", ["d"])

    assert passage in synthesizer._call_llm.call_args.kwargs["user"]


async def test_a_passage_from_the_middle_is_shown_with_the_opening_of_its_document():
    """Two leases can have the same clause with other values, and only the opening names them."""
    from app.services.multi_doc_synthesizer import MultiDocSynthesizer

    opening = "Lease of Mateo Lindqvist."
    record = MagicMock(id="r", document_id="d", document_type="lease", confidence_score=0.9)
    record.raw_text = f"{opening} {words(800)}"
    piece = MagicMock(id="p", content_text="The tenant must give notice of 92 days.")
    tools = RagTools(db=AsyncMock())
    with (
        patch("app.services.embedder.embed", AsyncMock(return_value=[0.1] * 768)),
        patch(
            "app.services.vector_search.nearest_records",
            AsyncMock(return_value=[(record, piece, 0.2)]),
        ),
    ):
        results = await tools.search_vectors("notice")
        synthesizer = MultiDocSynthesizer(tools=tools, model_router=MagicMock())
        synthesizer._call_llm = AsyncMock(return_value="NONE")
        await synthesizer.synthesize("notice", ["d"])
    agent = AgenticRAG(tools=MagicMock(), model_router=MagicMock())
    agent._call_llm = AsyncMock(return_value="ok")
    await agent._generate_answer("notice", results, models=["m"])

    for prompt in (
        agent._call_llm.call_args.kwargs["user"],
        agent._build_evaluate_prompt("notice", results),
        synthesizer._call_llm.call_args.kwargs["user"],
    ):
        assert prompt.index(opening) < prompt.index(piece.content_text)

    piece.content_text = record.raw_text[:2000]
    assert agent._build_evaluate_prompt("notice", results).count(opening) == 1


async def test_equal_hybrid_scores_come_back_in_the_same_order_every_time():
    def hits(prefix):
        return [hit(f"{prefix}{i}").model_copy(update={"metadata": {"record_id": f"{prefix}{i}"}})
                for i in range(8)]

    tools = RagTools(db=AsyncMock())
    tools.search_vectors = AsyncMock(return_value=hits("v"))
    tools.search_bm25 = AsyncMock(return_value=hits("b"))

    results = await tools.search_hybrid("q", top_k=16)

    assert [r.content for r in results] == [f"{p}{i}" for i in range(8) for p in "vb"]
