"""Caller doc_ids scope cannot be overridden by the model (no model calls, all fakes)."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from app.services.agentic_rag import AgenticRAG
from app.services.rag_tools import RagTools, SearchResult

SEARCH_TOOLS = ("search_vectors", "search_bm25", "search_hybrid", "search_graph")


def _tools() -> MagicMock:
    tools = MagicMock(spec=RagTools)
    hit = SearchResult(doc_id="allowed", chunk_id="c1", content="text", score=0.9)
    for name in SEARCH_TOOLS:
        setattr(tools, name, AsyncMock(return_value=[hit]))
    tools.lookup_metadata = AsyncMock(return_value={"doc_id": "x"})
    return tools


def _router() -> MagicMock:
    router = MagicMock()

    async def _call(operation, chain, call_fn):
        return await call_fn(chain[0]), chain[0]

    router.call_with_fallback = _call
    return router


def _fake_model(think: dict) -> MagicMock:
    """Fake model: first reply is the think step, then confident evaluate replies."""
    evaluate = json.dumps({"confidence": 0.95, "final_answer": "ok"})
    texts = [json.dumps(think), evaluate, evaluate, evaluate]
    responses = []
    for t in texts:
        r = MagicMock()
        r.content = [MagicMock(text=t)]
        r.usage = MagicMock(input_tokens=10, output_tokens=10)
        responses.append(r)
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=responses)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("action", SEARCH_TOOLS)
@pytest.mark.parametrize("model_doc_ids", [["attacker-doc"], [], None])
async def test_caller_scope_overrides_model_doc_ids(monkeypatch, action, model_doc_ids):
    action_input: dict = {"query": "q"}
    if model_doc_ids is not None:
        action_input["doc_ids"] = model_doc_ids
    think = {"thought": "t", "action": action, "action_input": action_input}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", MagicMock(return_value=_fake_model(think)))
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=_router())

    result = await agent.search("question", doc_ids=["allowed"], max_iterations=1)

    kwargs = getattr(tools, action).call_args.kwargs
    assert kwargs["doc_ids"] == ["allowed"]
    assert result.reasoning_trace[0].action_input["doc_ids"] == ["allowed"]


@pytest.mark.asyncio
async def test_empty_caller_scope_is_not_widened_by_model(monkeypatch):
    think = {"thought": "t", "action": "search_hybrid", "action_input": {"query": "q", "doc_ids": ["x"]}}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", MagicMock(return_value=_fake_model(think)))
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=_router())

    await agent.search("question", doc_ids=[], max_iterations=1)

    assert tools.search_hybrid.call_args.kwargs["doc_ids"] == []


@pytest.mark.asyncio
async def test_no_caller_scope_leaves_model_input_alone():
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=MagicMock())
    await agent._execute_tool("search_bm25", {"query": "q", "doc_ids": ["m"]})
    assert tools.search_bm25.call_args.kwargs["doc_ids"] == ["m"]


@pytest.mark.asyncio
async def test_lookup_metadata_denied_outside_scope():
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=MagicMock())

    _, obs = await agent._execute_tool(
        "lookup_metadata", {"doc_id": "other"}, scope_doc_ids=["allowed"]
    )
    assert "denied" in obs
    tools.lookup_metadata.assert_not_called()

    await agent._execute_tool("lookup_metadata", {"doc_id": "allowed"}, scope_doc_ids=["allowed"])
    tools.lookup_metadata.assert_awaited_once()


@pytest.mark.asyncio
async def test_lookup_metadata_denied_with_empty_scope():
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=MagicMock())
    _, obs = await agent._execute_tool("lookup_metadata", {"doc_id": "d"}, scope_doc_ids=[])
    assert "denied" in obs
    tools.lookup_metadata.assert_not_called()


@pytest.mark.asyncio
async def test_rag_tools_lookup_metadata_enforces_allow_list():
    db = MagicMock()
    db.execute = AsyncMock()
    rt = RagTools(db=db)
    out = await rt.lookup_metadata(str(uuid.uuid4()), allowed_doc_ids=[str(uuid.uuid4())])
    assert out == {}
    db.execute.assert_not_called()
    assert await rt.lookup_metadata(str(uuid.uuid4()), allowed_doc_ids=[]) == {}
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_rag_tools_empty_doc_ids_filters_everything():
    db = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=result)
    rt = RagTools(db=db)
    await rt.search_bm25("q", top_k=3, doc_ids=[])
    stmt = db.execute.call_args.args[0]
    assert "IN" in str(stmt.compile()).upper().replace("\n", " ") or "false" in str(stmt).lower()
