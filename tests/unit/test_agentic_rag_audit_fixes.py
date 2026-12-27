"""Regression tests for the AgenticRAG audit fixes (no model calls, all mocked)."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from app.services.agentic_rag import AgenticRAG
from app.services.rag_tools import RagTools, SearchResult


def _result(doc_id: str = "d1") -> SearchResult:
    return SearchResult(doc_id=doc_id, chunk_id=f"c-{doc_id}", content="sample", score=0.9)


def _tools() -> MagicMock:
    tools = MagicMock(spec=RagTools)
    for name in ("search_vectors", "search_bm25", "search_hybrid", "search_graph"):
        setattr(tools, name, AsyncMock(return_value=[_result()]))
    tools.lookup_metadata = AsyncMock(return_value={})
    return tools


def _passthrough_router() -> MagicMock:
    router = MagicMock()

    async def _call(operation, chain, call_fn):
        return await call_fn(chain[0]), chain[0]

    router.call_with_fallback = _call
    return router


def _client(text: str) -> MagicMock:
    response = MagicMock()
    response.content = [MagicMock(text=text)]
    response.usage = MagicMock(input_tokens=1000, output_tokens=500)
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=response)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["search_hybrid", "search_graph"])
async def test_doc_ids_reach_hybrid_and_graph_tools(action: str) -> None:
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=MagicMock())

    await agent._execute_tool(action, {"query": "q", "doc_ids": ["d1", "d2"]})

    kwargs = getattr(tools, action).call_args.kwargs
    assert kwargs["doc_ids"] == ["d1", "d2"]


@pytest.mark.asyncio
async def test_graph_search_filters_hits_by_doc_ids(monkeypatch) -> None:
    from app.config import settings
    from app.services.graph_rag import store

    hit = lambda doc: MagicMock(  # noqa: E731
        doc_id=doc, chunk_id=f"c-{doc}", text="t", score=0.5, source="graph", entity_ids=[]
    )
    seen_k: list[int] = []
    kept, dropped = str(uuid.uuid4()), str(uuid.uuid4())

    def fake_search(query: str, k: int):
        seen_k.append(k)
        return [hit(kept), hit(dropped), hit(kept)]

    monkeypatch.setattr(settings, "graph_retrieval_enabled", True)
    monkeypatch.setattr(store, "search_graph", fake_search)

    rows = MagicMock()
    rows.all.return_value = [(kept, "keep"), (dropped, "drop")]
    db = MagicMock(execute=AsyncMock(return_value=rows))

    results = await RagTools(db=db).search_graph("q", top_k=5, doc_ids=["keep"])

    assert [r.doc_id for r in results] == ["keep", "keep"]
    assert seen_k[0] >= 50  # over-fetched so the filter does not starve the result list


@pytest.mark.asyncio
async def test_hybrid_forwards_doc_ids_to_both_legs() -> None:
    tools = RagTools(db=MagicMock())
    tools.search_vectors = AsyncMock(return_value=[_result()])  # type: ignore[method-assign]
    tools.search_bm25 = AsyncMock(return_value=[_result()])  # type: ignore[method-assign]

    await tools.search_hybrid("q", top_k=3, doc_ids=["d1"])

    assert tools.search_vectors.call_args.kwargs["doc_ids"] == ["d1"]
    assert tools.search_bm25.call_args.kwargs["doc_ids"] == ["d1"]


@pytest.mark.asyncio
async def test_stream_survives_degradation_before_any_step(monkeypatch) -> None:
    """A spend-ceiling stop right after ACT appends no step; the stream must not IndexError."""
    from app.config import settings

    monkeypatch.setattr(settings, "spend_ceiling_enabled", True)
    monkeypatch.setattr(settings, "spend_ceiling_per_request_usd", 1e-9)
    think = json.dumps({"thought": "t", "action": "search_hybrid", "action_input": {"query": "q"}})
    monkeypatch.setattr(anthropic, "AsyncAnthropic", MagicMock(return_value=_client(think)))
    agent = AgenticRAG(tools=_tools(), model_router=_passthrough_router())

    events = [e async for e in agent.search_stream("question", max_iterations=3)]

    assert events[-1].event_type == "done"
    assert events[-1].result.degraded is True
    assert all(e.event_type != "step" for e in events[:-1])


@pytest.mark.asyncio
async def test_one_anthropic_client_per_agent(monkeypatch) -> None:
    factory = MagicMock(return_value=_client("{}"))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", factory)
    agent = AgenticRAG(tools=_tools(), model_router=_passthrough_router())

    for _ in range(3):
        await agent._call_llm(system="s", user="u", models=["m"], operation="rag_think")

    assert factory.call_count == 1
