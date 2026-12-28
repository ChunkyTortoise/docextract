"""One record is one result, whichever search found it."""

from __future__ import annotations

from app.services.agentic_rag import _deduplicate, _merge_results
from app.services.rag_tools import RagTools, SearchResult


def vector_hit(record_id: str, content: str, score: float = 0.9) -> SearchResult:
    """The shape search_vectors returns: chunk_id is the embedding id."""
    return SearchResult(
        doc_id=f"doc-{record_id}",
        chunk_id=f"embedding-{record_id}",
        content=content,
        score=score,
        metadata={"record_id": record_id},
    )


def bm25_hit(record_id: str, content: str, score: float = 1.0) -> SearchResult:
    """The shape search_bm25 returns: chunk_id is the record id."""
    return SearchResult(
        doc_id=f"doc-{record_id}",
        chunk_id=record_id,
        content=content,
        score=score,
        metadata={"record_id": record_id},
    )


class _Legs(RagTools):
    """RagTools with the two database searches replaced; fusion is the real code."""

    def __init__(self, vectors: list[SearchResult], bm25: list[SearchResult]) -> None:
        super().__init__(db=object())
        self._vectors, self._bm25 = vectors, bm25

    async def search_vectors(self, query, top_k=5, doc_ids=None):
        return self._vectors

    async def search_bm25(self, query, top_k=5, doc_ids=None):
        return self._bm25


async def test_record_found_by_both_searches_is_fused_and_ranks_first():
    tools = _Legs(
        vectors=[vector_hit("a", "only vector"), vector_hit("b", "short")],
        bm25=[bm25_hit("c", "only keyword"), bm25_hit("b", "short and then the answer")],
    )

    results = await tools.search_hybrid("query", top_k=5)

    ids = [r.metadata["record_id"] for r in results]
    assert sorted(ids) == ["a", "b", "c"]
    assert ids[0] == "b"
    assert results[0].content == "short and then the answer"


async def test_longer_vector_content_is_kept_too():
    tools = _Legs(vectors=[vector_hit("a", "the longer text")], bm25=[bm25_hit("a", "text")])

    (result,) = await tools.search_hybrid("query")

    assert result.content == "the longer text"


async def test_results_without_a_record_id_stay_separate():
    chunks = [SearchResult(doc_id="d", chunk_id=c, content=c, score=0.5) for c in ("1", "2")]

    results = await _Legs(vectors=chunks, bm25=[]).search_hybrid("query")

    assert sorted(r.chunk_id for r in results) == ["1", "2"]


def test_agent_merge_treats_one_record_as_one_result():
    merged = _merge_results([vector_hit("a", "short")], [bm25_hit("a", "short and longer")])

    assert [r.content for r in merged] == ["short and longer"]


def test_agent_sources_list_each_record_once():
    sources = _deduplicate([vector_hit("a", "short"), bm25_hit("a", "short and longer")])

    assert [r.content for r in sources] == ["short and longer"]
