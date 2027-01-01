"""Tool definitions for agentic RAG — each tool wraps an existing service."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from pydantic import BaseModel

from app.services.llm_response import text_of, thinking_kwargs

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------


class SearchResult(BaseModel):
    doc_id: str
    chunk_id: str | None = None
    content: str
    score: float
    metadata: dict = {}


def result_key(result: SearchResult) -> str:
    """Identity of a result. Searches number chunks differently but share record_id."""
    return result.metadata.get("record_id") or result.chunk_id or result.doc_id


# Searches can match different passages of one record. A result keeps the newest few, so a
# prompt stays within MAX_PASSAGES pieces of text per source.
MAX_PASSAGES = 3
PASSAGE_BREAK = "\n[...]\n"


# Start of the document that a prompt shows with a passage from further down.
OPENING_CHARS = 300


def prompt_text(result: SearchResult) -> str:
    """The content of *result* for a prompt, after the opening of its document.

    A passage from the middle of a contract does not say whose contract it is.
    """
    opening = result.metadata.get("opening", "")
    if opening in result.content:
        return result.content
    return f"{opening}{PASSAGE_BREAK}{result.content}"


def _join_passages(kept: str, new: str) -> str:
    passages = kept.split(PASSAGE_BREAK)
    for passage in new.split(PASSAGE_BREAK):
        if not any(passage in p for p in passages):
            passages = [p for p in passages if p not in passage] + [passage]
    return PASSAGE_BREAK.join(passages[-MAX_PASSAGES:])


def fuse_by_record(results: list[SearchResult]) -> dict[str, SearchResult]:
    """Keep one result per key, the first seen, with the different passages of its copies."""
    fused: dict[str, SearchResult] = {}
    for result in results:
        kept = fused.setdefault(result_key(result), result)
        content = _join_passages(kept.content, result.content)
        if content != kept.content:
            fused[result_key(result)] = kept.model_copy(update={"content": content})
    return fused


# ---------------------------------------------------------------------------
# RagTools
# ---------------------------------------------------------------------------


class RagTools:
    """Tools the agentic RAG system can call (vector, BM25, hybrid, graph, metadata, rerank).

    All methods are async and return list[SearchResult] (or dict for metadata).
    Injecting db/client via constructor keeps everything unit-testable.
    """

    def __init__(
        self,
        db: AsyncSession | None = None,
        anthropic_client: AsyncAnthropic | None = None,
    ) -> None:
        self._db = db
        self._anthropic_client = anthropic_client
        # Searches and lookups that errored. They return empty, so callers read this to
        # tell an outage from nothing found.
        self.failures = 0

    def _note_failure(self, doc_ids: list[str] | None) -> None:
        try:
            for doc_id in doc_ids or []:
                uuid.UUID(str(doc_id))
        except ValueError:
            return  # a malformed id sent by the model, not an outage
        self.failures += 1

    # ------------------------------------------------------------------
    # Vector search
    # ------------------------------------------------------------------

    async def search_vectors(
        self,
        query: str,
        top_k: int = 5,
        doc_ids: list[str] | None = None,
    ) -> list[SearchResult]:
        """Semantic vector search using pgvector cosine distance.

        Each record is one result, and its content is the piece of text nearest to *query*.
        """
        if self._db is None:
            logger.warning("search_vectors called without DB session — returning empty")
            return []

        from app.services.embedder import embed
        from app.services.vector_search import nearest_records

        try:
            query_vector = await embed(query, db=self._db)
            rows = await nearest_records(self._db, query_vector, top_k, doc_ids=doc_ids)

            return [
                SearchResult(
                    doc_id=str(record.document_id),
                    chunk_id=str(embedding.id),
                    content=embedding.content_text,
                    score=round(1 - distance, 4),
                    metadata={
                        "record_id": str(record.id),
                        "document_type": record.document_type,
                        "confidence_score": record.confidence_score,
                        "opening": (record.raw_text or "")[:OPENING_CHARS],
                    },
                )
                for record, embedding, distance in rows
            ]
        except Exception as exc:
            logger.warning("search_vectors failed: %s", exc)
            self._note_failure(doc_ids)
            return []

    # ------------------------------------------------------------------
    # BM25 search
    # ------------------------------------------------------------------

    async def search_bm25(
        self,
        query: str,
        top_k: int = 5,
        doc_ids: list[str] | None = None,
    ) -> list[SearchResult]:
        """BM25 keyword search over raw text of extracted records.

        The content of a result is the piece of the raw text that matches *query* best.
        """
        if self._db is None:
            logger.warning("search_bm25 called without DB session — returning empty")
            return []

        from sqlalchemy import desc, select

        from app.models.record import ExtractedRecord
        from app.services.bm25 import best_passage, build_index, search_bm25

        try:
            stmt = select(ExtractedRecord).order_by(desc(ExtractedRecord.created_at)).limit(10_000)
            if doc_ids is not None:
                import uuid as uuid_mod

                uuid_list = [uuid_mod.UUID(d) for d in doc_ids]
                stmt = stmt.where(ExtractedRecord.document_id.in_(uuid_list))

            result = await self._db.execute(stmt)
            records = result.scalars().all()

            if not records:
                return []

            texts = [r.raw_text or "" for r in records]
            record_ids = [str(r.id) for r in records]
            index = build_index(texts)
            hits = search_bm25(query, index, record_ids, limit=top_k)

            if not hits:
                return []

            max_score = max(s for _, s in hits) or 1.0
            id_to_record = {str(r.id): r for r in records}

            return [
                SearchResult(
                    doc_id=str(id_to_record[rid].document_id),
                    chunk_id=rid,
                    content=best_passage(query, id_to_record[rid].raw_text or ""),
                    score=round(score / max_score, 4),
                    metadata={
                        "record_id": rid,
                        "document_type": id_to_record[rid].document_type,
                        "confidence_score": id_to_record[rid].confidence_score,
                        "opening": (id_to_record[rid].raw_text or "")[:OPENING_CHARS],
                    },
                )
                for rid, score in hits
                if rid in id_to_record
            ]
        except Exception as exc:
            logger.warning("search_bm25 failed: %s", exc)
            self._note_failure(doc_ids)
            return []

    # ------------------------------------------------------------------
    # Graph search (entity graph + BM25)
    # ------------------------------------------------------------------

    async def search_graph(
        self,
        query: str,
        top_k: int = 5,
        doc_ids: list[str] | None = None,
    ) -> list[SearchResult]:
        """Graph-aware retrieval over the persisted knowledge graph.

        When *doc_ids* is given, only hits from those documents are returned. The graph
        store has no document filter, so it is over-fetched and filtered here.

        The store files text under record ids, which are looked up here to get the document
        ids that callers use. Text of a record that no longer exists is left out.
        """
        from app.config import settings

        if not settings.graph_retrieval_enabled:
            return []
        if self._db is None:
            logger.warning("search_graph called without DB session — returning empty")
            return []

        from sqlalchemy import select

        from app.models.record import ExtractedRecord
        from app.services.bm25 import best_passage
        from app.services.graph_rag.store import search_graph as store_search_graph

        try:
            allowed = {str(d) for d in doc_ids} if doc_ids is not None else None
            fetch_k = max(top_k * 5, 50) if allowed else top_k
            hits = store_search_graph(query, k=fetch_k)
            if not hits:
                return []
            rows = await self._db.execute(
                select(ExtractedRecord.id, ExtractedRecord.document_id).where(
                    ExtractedRecord.id.in_({hit.doc_id for hit in hits})
                )
            )
            document_of = {str(record): str(document) for record, document in rows.all()}
            hits = [h for h in hits if h.doc_id in document_of]
            if allowed is not None:
                hits = [h for h in hits if document_of[h.doc_id] in allowed][:top_k]
            return [
                SearchResult(
                    doc_id=document_of[hit.doc_id],
                    # Chunk numbers restart at 0 in every record
                    chunk_id=f"{hit.doc_id}:{hit.chunk_id}",
                    content=best_passage(query, hit.text),
                    score=round(hit.score, 4),
                    metadata={"source": hit.source, "entity_ids": hit.entity_ids},
                )
                for hit in hits
            ]
        except Exception as exc:
            logger.warning("search_graph failed: %s", exc)
            self._note_failure(doc_ids)
            return []

    # ------------------------------------------------------------------
    # Hybrid search (vector + BM25 RRF)
    # ------------------------------------------------------------------

    async def search_hybrid(
        self,
        query: str,
        top_k: int = 5,
        alpha: float = 0.5,
        doc_ids: list[str] | None = None,
    ) -> list[SearchResult]:
        """Hybrid search combining vector and BM25 via Reciprocal Rank Fusion.

        *doc_ids* restricts both legs to those documents.
        """
        if self._db is None:
            logger.warning("search_hybrid called without DB session — returning empty")
            return []

        try:
            vector_results = await self.search_vectors(query, top_k=top_k * 2, doc_ids=doc_ids)
            bm25_results = await self.search_bm25(query, top_k=top_k * 2, doc_ids=doc_ids)

            # Build rank maps keyed by record
            vector_ranks: dict[str, int] = {result_key(r): i for i, r in enumerate(vector_results)}
            bm25_ranks: dict[str, int] = {result_key(r): i for i, r in enumerate(bm25_results)}
            all_keys = set(vector_ranks) | set(bm25_ranks)
            k = 60  # RRF constant

            scored: list[tuple[SearchResult, float]] = []
            result_map = fuse_by_record([*vector_results, *bm25_results])

            for key in result_map:  # in a fixed order, so equal scores do not trade places
                v_rank = vector_ranks.get(key, len(all_keys))
                b_rank = bm25_ranks.get(key, len(all_keys))
                rrf = alpha / (k + v_rank) + (1 - alpha) / (k + b_rank)
                scored.append((result_map[key], rrf))

            scored.sort(key=lambda x: x[1], reverse=True)

            return [
                SearchResult(
                    doc_id=r.doc_id,
                    chunk_id=r.chunk_id,
                    content=r.content,
                    score=round(score, 6),
                    metadata=r.metadata,
                )
                for r, score in scored[:top_k]
            ]
        except Exception as exc:
            logger.warning("search_hybrid failed: %s", exc)
            self._note_failure(doc_ids)
            return []

    # ------------------------------------------------------------------
    # Metadata lookup
    # ------------------------------------------------------------------

    async def lookup_metadata(self, doc_id: str, allowed_doc_ids: list[str] | None = None) -> dict:
        """Retrieve document-level metadata for a given doc_id.

        When *allowed_doc_ids* is not None, only those documents may be read; any
        other doc_id (or an empty allow-list) returns an empty dict.
        """
        if allowed_doc_ids is not None and str(doc_id) not in {str(d) for d in allowed_doc_ids}:
            logger.warning("lookup_metadata denied: doc_id outside caller scope")
            return {}
        if self._db is None:
            logger.warning("lookup_metadata called without DB session")
            return {}

        from sqlalchemy import select

        from app.models.record import ExtractedRecord

        try:
            uid = uuid.UUID(doc_id)
            result = await self._db.execute(
                select(ExtractedRecord).where(ExtractedRecord.document_id == uid).limit(1)
            )
            record = result.scalar_one_or_none()
            if record is None:
                return {}
            return {
                "doc_id": doc_id,
                "document_type": record.document_type,
                "confidence_score": record.confidence_score,
                "needs_review": record.needs_review,
                "validation_status": record.validation_status,
                "created_at": record.created_at.isoformat() if record.created_at else None,
            }
        except Exception as exc:
            logger.warning("lookup_metadata failed for doc_id=%s: %s", doc_id, exc)
            self._note_failure([doc_id])
            return {}

    # ------------------------------------------------------------------
    # Rerank via Claude
    # ------------------------------------------------------------------

    async def rerank_results(
        self,
        query: str,
        results: list[SearchResult],
    ) -> list[SearchResult]:
        """Ask Claude to re-rank results by relevance to the query.

        Falls back gracefully to the original order on any error.
        """
        if not results:
            return results

        if self._anthropic_client is None:
            logger.warning(
                "rerank_results called without Anthropic client — returning original order"
            )
            return results

        from app.config import settings

        snippets = "\n".join(f"[{i}] {r.content[:300]}" for i, r in enumerate(results))
        prompt = (
            f'Given the query: "{query}"\n\n'
            f"Re-rank the following {len(results)} passages by relevance (most relevant first).\n"
            f"Return ONLY a JSON array of zero-based indices, e.g. [2, 0, 1].\n\n"
            f"Passages:\n{snippets}"
        )

        try:
            response = await self._anthropic_client.messages.create(
                model=settings.classification_models[0],
                max_tokens=256,
                **thinking_kwargs(settings.classification_models[0]),
                messages=[{"role": "user", "content": prompt}],
            )
            raw = text_of(response).strip()

            import json
            import re

            match = re.search(r"\[[\d,\s]+\]", raw)
            if not match:
                return results
            order = json.loads(match.group(0))
            reranked = []
            seen: set[int] = set()
            for idx in order:
                if isinstance(idx, int) and 0 <= idx < len(results) and idx not in seen:
                    reranked.append(results[idx])
                    seen.add(idx)
            # Append any results not mentioned in the rerank order
            for i, r in enumerate(results):
                if i not in seen:
                    reranked.append(r)
            return reranked
        except Exception as exc:
            logger.warning("rerank_results failed: %s", exc)
            return results
