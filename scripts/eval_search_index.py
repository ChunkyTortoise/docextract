#!/usr/bin/env python3
"""Search over whole documents, their first 2,000 characters, and keywords, compared.

The row "whole document, title and question format" is what the app does now. The other vector and
hybrid rows are earlier versions of the index, and an old index asked by the current app.

Builds synthetic documents of about 8,000 characters (evals/search_index), stores them in an
empty PostgreSQL database and asks 60 labelled questions through the search code the agent
uses (app/services/rag_tools.py). The answer to each question stands early, in the middle or
late in its document.

By default the embedder is a word count hashed into 768 numbers. It costs nothing, needs no key and
always gives the same result. It is NOT the production embedder: it only sees shared words, so
these numbers say how much of a document the index reaches, not how good Gemini search is.

Everything happens in one transaction that is rolled back. The database must be on this
machine, be named docextract_test*, have the pgvector extension available and hold no records.

    createdb docextract_test_search
    python scripts/eval_search_index.py \\
        --database-url postgresql+asyncpg://user@localhost/docextract_test_search

Without --database-url only the labels are checked.

With --live the app's own Gemini embedder is used instead. That needs GEMINI_API_KEY, sends the
synthetic documents to Google and can cost money: about 840,000 characters in 240 requests. On the
free tier it waits for the per-minute limit. 440,000 characters took about 5 minutes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import random
import re
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, HashingVectorizer
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from app.models.database import Base  # noqa: E402
from app.models.document import Document  # noqa: E402
from app.models.embedding import DocumentEmbedding  # noqa: E402
from app.models.job import ExtractionJob  # noqa: E402
from app.models.record import ExtractedRecord  # noqa: E402
from app.services import embedder  # noqa: E402
from app.services.chunker import split_for_index, title_for_index  # noqa: E402
from app.services.rag_tools import RagTools  # noqa: E402

DATA = REPO / "evals" / "search_index"
K = 3
OLD_INDEX_CHARS = 2000  # what the worker embedded before
RAW_TEXT_CHARS = 5000  # what the worker keeps in raw_text, which keyword search reads
BANDS = {
    "early": (0, OLD_INDEX_CHARS),
    "middle": (OLD_INDEX_CHARS, RAW_TEXT_CHARS),
    "late": (RAW_TEXT_CHARS, 10**9),
}
KINDS = ("exact", "plain", "paraphrase", "named")
# Filler goes in until the text is this long, then the sentences of that position follow.
STARTS = {"early": 0, "middle": 2600, "late": 5400}

_vectorizer = HashingVectorizer(n_features=embedder.OUTPUT_DIM, stop_words="english", norm="l2")


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower())) - ENGLISH_STOP_WORDS


def build_documents() -> dict[str, str]:
    """The text of every document by id. The same on every run."""
    data = json.loads((DATA / "documents.json").read_text())
    texts: dict[str, str] = {}
    for number, spec in enumerate(data["documents"] + data["distractors"]):
        family = data["families"][spec["family"]]
        filler = family["paragraphs"] + data["boilerplate"]
        random.Random(spec["id"]).shuffle(filler)
        text = family["title"].format(**spec)
        for position, value in zip(BANDS, spec["values"], strict=True):
            # Late sentences are spread over the rest of the document.
            start = STARTS[position] + (number % 4 * 700 if position == "late" else 0)
            while len(text) < start:
                text += "\n\n" + filler.pop()
            clause = family["clauses"][position].format(value=value)
            fact = spec.get("facts", {}).get(position)
            text += "\n\n" + " ".join(filter(None, [filler.pop(), clause, fact, filler.pop()]))
        texts[spec["id"]] = "\n\n".join([text, *filler])
    return texts


def check_labels(texts: dict[str, str], queries: list[dict[str, str]]) -> list[str]:
    """What is wrong with the labels. Empty when each says where its answer really stands."""
    problems = []
    for query in queries:
        name = f"{query['document']} {query['position']}"
        text, answer = texts[query["document"]], query["answer"]
        low, high = BANDS[query["position"]]
        start = text.find(answer)
        if text.count(answer) != 1:
            problems.append(f"{name}: the answer is in the document {text.count(answer)} times")
        elif start < low or start + len(answer) > high:
            problems.append(f"{name}: the answer starts at {start}")
        if sum(answer in other for other in texts.values()) != 1:
            problems.append(f"{name}: the answer is in another document too")
        shared = _words(query["question"]) & _words(answer)
        if query["kind"] == "paraphrase" and shared:
            problems.append(f"{name}: the paraphrase shares {sorted(shared)}")
    for position in BANDS:
        for kind in KINDS:
            count = sum(q["position"] == position and q["kind"] == kind for q in queries)
            if count != 5:
                problems.append(f"{position} {kind}: {count} queries, not 5")
    return problems


# Both take the place of embedder._embed_content, below the app's own formatting of the text.
async def _stand_in(
    contents: list, db: Any, max_wait: float, deadline: float | None = None
) -> tuple[list[list[float]], float]:
    texts = [c if isinstance(c, str) else c.parts[0].text for c in contents]
    return _vectorizer.transform(texts).toarray().tolist(), 0.0


_send = embedder._embed_content
_live_questions: dict[str, list[float]] = {}


async def _send_live(
    contents: list, db: Any, max_wait: float, deadline: float | None = None
) -> tuple[list[list[float]], float]:
    """Gemini. A question waits for the rate limit too, and is sent once."""
    if not isinstance(contents[0], str):
        return await _send(contents, db, max_wait, deadline)
    (question,) = contents
    if question not in _live_questions:
        vectors, _ = await _send(contents, db, embedder.MAX_WAIT_SECONDS)
        _live_questions[question] = vectors[0]
    return [_live_questions[question]], 0.0


@contextlib.contextmanager
def _plain_questions() -> Iterator[None]:
    """Questions without the search format, as the app sent them before."""
    current = embedder.format_question
    embedder.format_question = lambda question: question  # type: ignore[assignment]
    try:
        yield
    finally:
        embedder.format_question = current


def _no_network() -> None:
    raise RuntimeError("this script must not call the embedding API")


def _id(kind: str, name: str) -> uuid.UUID:
    """Fixed ids, so results with equal scores come back in the same order on every run."""
    return uuid.uuid5(uuid.NAMESPACE_OID, f"{kind}:{name}")


async def _store(db: AsyncSession, texts: dict[str, str]) -> None:
    for name in texts:
        db.add(
            Document(
                id=_id("document", name),
                original_filename=name,
                stored_path=name,
                file_size_bytes=1,
                mime_type="text/plain",
                sha256_hash=name,
            )
        )
    await db.flush()
    for name in texts:
        db.add(ExtractionJob(id=_id("job", name), document_id=_id("document", name), status="done"))
    await db.flush()
    for number, (name, text) in enumerate(texts.items()):
        db.add(
            ExtractedRecord(
                id=_id("record", name),
                job_id=_id("job", name),
                document_id=_id("document", name),
                document_type="unknown",
                extracted_data={},
                raw_text=text[:RAW_TEXT_CHARS],
                confidence_score=0.9,
                # Keyword search reads the newest first, so equal times would leave it open.
                created_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=number),
            )
        )
    await db.flush()


async def _index(
    db: AsyncSession, pieces: dict[str, list[str]], titles: dict[str, str] | None = None
) -> None:
    """Replace the index with *pieces* of text by document, embedded with *titles* if given."""
    await db.execute(delete(DocumentEmbedding))
    for name, chunks in pieces.items():
        inputs = [embedder.format_piece(titles[name], c) for c in chunks] if titles else chunks
        vectors = await embedder.embed_batch(inputs)
        for number, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
            db.add(
                DocumentEmbedding(
                    id=_id("piece", f"{name}:{number}"),
                    record_id=_id("record", name),
                    chunk_index=number,
                    content_text=chunk,
                    embedding=vector,
                )
            )
    await db.flush()


async def _ask(search: Any, queries: list[dict[str, str]]) -> list[dict[str, Any]]:
    """For each query, the rank of the right document and whether its text holds the answer."""
    answers = []
    for query in queries:
        results = await search(query["question"], top_k=K)
        wanted = str(_id("document", query["document"]))
        rank = next((i for i, r in enumerate(results, 1) if r.doc_id == wanted), None)
        answers.append(
            {"rank": rank, "answer": bool(rank and query["answer"] in results[rank - 1].content)}
        )
    return answers


async def run(
    database_url: str, queries: list[dict[str, str]], texts: dict[str, str], live: bool = False
) -> dict:
    """Every way of searching, in one transaction that is rolled back."""
    embedder._embed_content = _send_live if live else _stand_in  # type: ignore[assignment]
    if not live:
        embedder._get_client = _no_network  # type: ignore[assignment]

    engine = create_async_engine(database_url)
    results: dict[str, list[dict[str, Any]]] = {}
    try:
        async with engine.connect() as connection:
            await connection.begin()
            await connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
            await connection.run_sync(Base.metadata.create_all)
            async with AsyncSession(
                connection, expire_on_commit=False, join_transaction_mode="rollback_only"
            ) as db:
                if await db.scalar(select(func.count()).select_from(ExtractedRecord)):
                    raise SystemExit("The database holds records. Use an empty one.")
                tools = RagTools(db=db)
                await _store(db, texts)
                results["Keyword"] = await _ask(tools.search_bm25, queries)
                whole = {n: split_for_index(t) for n, t in texts.items()}

                async def ask(label: str) -> None:
                    results[f"Vector, {label}"] = await _ask(tools.search_vectors, queries)
                    results[f"Hybrid, {label}"] = await _ask(tools.search_hybrid, queries)

                with _plain_questions():
                    await _index(db, {n: [t[:2000]] for n, t in texts.items()})
                    await ask("first 2,000 characters")
                    await _index(db, whole)
                    await ask("whole document")
                await ask("whole document, question format only")
                await _index(db, whole, {n: title_for_index(t) for n, t in texts.items()})
                await ask("whole document, title and question format")

                # Not something the app does: what the cut of raw_text costs keyword search.
                for name, text in texts.items():
                    await db.execute(
                        update(ExtractedRecord)
                        .where(ExtractedRecord.id == _id("record", name))
                        .values(raw_text=text)
                    )
                db.expire_all()
                results["Keyword, if it read the whole text"] = await _ask(
                    tools.search_bm25, queries
                )
            await connection.rollback()
    finally:
        await engine.dispose()
    return results


def table(
    results: dict, queries: list[dict[str, str]], field: str, groups: tuple[str, ...], by: str
) -> list[str]:
    """Markdown rows: queries that succeeded, in all and in each group."""
    lines = [
        "| Search | All | " + " | ".join(g.capitalize() for g in groups) + " |",
        "|---|" + "---|" * (len(groups) + 1),
    ]
    for label, answers in results.items():
        cells = []
        for group in (None, *groups):
            hits = [bool(a[field]) for q, a in zip(queries, answers) if group in (None, q[by])]
            cells.append(f"{sum(hits)} of {len(hits)}")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return lines


def report(results: dict, queries: list[dict[str, str]]) -> str:
    lines = []
    for title, field in (
        (f"Right document in the first {K} results (recall@{K})", "rank"),
        (f"Right document in the first {K}, and its returned text holds the answer", "answer"),
    ):
        for groups, by in ((tuple(BANDS), "position"), (KINDS, "kind")):
            lines += [f"### {title}, by {by}", "", *table(results, queries, field, groups, by), ""]
    lines += ["### Queries without the answer in the returned text", ""]
    for label, answers in results.items():
        missed = [
            f"{q['document']} {q['position']} {q['kind']}"
            + (" (document found)" if a["rank"] else "")
            for q, a in zip(queries, answers)
            if not a["answer"]
        ]
        lines.append(f"- {label}: {'; '.join(missed) or 'none'}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--database-url", help="postgresql+asyncpg URL of an empty local database")
    parser.add_argument("--out", type=Path, help="write the result of every query to this file")
    parser.add_argument(
        "--live", action="store_true", help="use Gemini: needs a key and can cost money"
    )
    args = parser.parse_args()

    texts = build_documents()
    queries = json.loads((DATA / "queries.json").read_text())["queries"]
    problems = check_labels(texts, queries)
    if problems:
        print("\n".join(problems))
        return 1
    lengths = sorted(map(len, texts.values()))
    print(
        f"{len(queries)} queries, {len(texts)} documents of {lengths[0]:,} to {lengths[-1]:,} "
        "characters. The labels fit the documents."
    )
    if not args.database_url:
        return 0

    url = make_url(args.database_url)
    if url.host not in {"localhost", "127.0.0.1", "::1"} or not (url.database or "").startswith(
        "docextract_test"
    ):
        print("Refusing: the database must be local and named docextract_test*.")
        return 2

    # The searches log an error and return nothing. Here that must not pass for a miss.
    errors: list[str] = []
    handler = logging.Handler(level=logging.WARNING)
    handler.emit = lambda record: errors.append(record.getMessage())  # type: ignore[method-assign]
    logging.getLogger("app.services.rag_tools").addHandler(handler)
    results = asyncio.run(run(args.database_url, queries, texts, args.live))
    if errors:
        print("\n".join(["A search failed:", *errors]))
        return 1

    print(report(results, queries))
    if args.out:
        rows = [
            {**query, "results": {label: answers[i] for label, answers in results.items()}}
            for i, query in enumerate(queries)
        ]
        args.out.write_text(json.dumps({"k": K, "queries": rows}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
