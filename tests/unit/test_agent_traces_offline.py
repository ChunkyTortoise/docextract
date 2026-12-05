"""Offline agent checks: frozen model responses replayed against AgenticRAG.

The scripted responses in evals/agent_traces/frozen_traces.json stand in for the model,
so these run with no API key. They pin down the agent's own behaviour: which tool it
runs for a given model decision, the iteration cap, and the spend ceiling. They say
nothing about how well a live model chooses tools; that stays unmeasured.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from app.services.agentic_rag import AgenticRAG
from app.services.rag_tools import RagTools, SearchResult

TRACES = json.loads(
    (Path(__file__).resolve().parents[2] / "evals" / "agent_traces" / "frozen_traces.json").read_text()
)["traces"]
TOOLS = ("search_vectors", "search_bm25", "search_hybrid", "search_graph")


def _tools() -> MagicMock:
    tools = MagicMock(spec=RagTools)
    hit = SearchResult(doc_id="d1", chunk_id="c1", content="Total due: 110.00 USD", score=0.9)
    for name in TOOLS:
        setattr(tools, name, AsyncMock(return_value=[hit]))
    tools.lookup_metadata = AsyncMock(return_value={})
    return tools


def _scripted_client(texts: list[str]) -> MagicMock:
    responses = []
    for text in texts:
        response = MagicMock()
        response.content = [MagicMock(text=text)]
        response.usage = MagicMock(input_tokens=1000, output_tokens=400)
        responses.append(response)
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=responses)
    return client


def _router() -> MagicMock:
    router = MagicMock()

    async def _call(operation, chain, call_fn):
        return await call_fn(chain[0]), chain[0]

    router.call_with_fallback = _call
    return router


@pytest.mark.asyncio
@pytest.mark.parametrize("trace", TRACES, ids=[t["name"] for t in TRACES])
async def test_frozen_trace_replay(trace, monkeypatch):
    from app.config import settings

    ceiling = trace["spend_ceiling_usd"]
    monkeypatch.setattr(settings, "spend_ceiling_enabled", ceiling is not None)
    if ceiling is not None:
        monkeypatch.setattr(settings, "spend_ceiling_per_request_usd", ceiling)

    client = _scripted_client(trace["llm_responses"])
    monkeypatch.setattr(anthropic, "AsyncAnthropic", MagicMock(return_value=client))
    tools = _tools()
    agent = AgenticRAG(tools=tools, model_router=_router())

    result = await agent.search(trace["question"], max_iterations=trace["max_iterations"])

    expect = trace["expect"]
    assert result.tools_used == expect["tools_used"]
    assert result.iterations == expect["iterations"]
    assert result.degraded is expect["degraded"]
    if "answer" in expect:
        assert result.answer == expect["answer"]
    if "degradation_reason" in expect:
        assert result.degradation_reason == expect["degradation_reason"]
    if "llm_calls" in expect:
        assert client.messages.create.await_count == expect["llm_calls"]
    for name in TOOLS:
        assert getattr(tools, name).await_count == expect["tool_calls"].get(name, 0), name
    # The agent never needs more model calls than the script holds (no hidden extra turns).
    assert client.messages.create.await_count <= len(trace["llm_responses"])


def test_every_trace_documents_what_it_checks():
    assert len(TRACES) >= 5
    assert len({t["name"] for t in TRACES}) == len(TRACES)
    assert all(t["description"] for t in TRACES)


def test_request_schema_allows_more_iterations_than_the_default():
    """Documents the gap the README states: default 3, request cap 10."""
    from app.api.agent_search import AgentSearchRequest

    assert AgentSearchRequest(question="q").max_iterations == 3
    assert AgentSearchRequest(question="q", max_iterations=10).max_iterations == 10
    with pytest.raises(ValueError):
        AgentSearchRequest(question="q", max_iterations=11)
