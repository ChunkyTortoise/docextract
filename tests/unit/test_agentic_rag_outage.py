"""Model down, search down and nothing found must give different answers (no model calls)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import anthropic
import pytest

from app.services.agentic_rag import AgenticRAG, AgenticRAGResult
from app.services.rag_tools import RagTools, SearchResult

INTERNAL_DETAIL = "connection to db.internal.example:5432 refused"
PASSAGE = "Total due: 110.00 USD"


def _think(action: str = "search_hybrid") -> str:
    return json.dumps({"thought": "t", "action": action, "action_input": {"query": "q"}})


def _evaluate(confidence: float = 0.9, answer: object = "110.00 USD") -> str:
    return json.dumps({"confidence": confidence, "reasoning": "r", "final_answer": answer})


def _tools(results: list[SearchResult] | None = None, error: Exception | None = None) -> MagicMock:
    tools = MagicMock(spec=RagTools)
    hits = [SearchResult(doc_id="d1", chunk_id="c1", content=PASSAGE, score=0.9)]
    for name in ("search_vectors", "search_bm25", "search_hybrid", "search_graph"):
        mock = AsyncMock(return_value=hits if results is None else results, side_effect=error)
        setattr(tools, name, mock)
    return tools


def _agent(monkeypatch, replies: list, tools=None) -> AgenticRAG:
    """Real agent over a scripted client. A reply is text or an exception to raise."""
    side_effect = []
    for reply in replies:
        if isinstance(reply, str):
            response = MagicMock()
            response.content = [MagicMock(text=reply)]
            reply = response
        side_effect.append(reply)
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=side_effect)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", MagicMock(return_value=client))

    router = MagicMock()

    async def _call(operation, chain, call_fn):
        return await call_fn(chain[0]), chain[0]

    router.call_with_fallback = _call
    return AgenticRAG(tools=tools or _tools(), model_router=router)


async def _run(agent: AgenticRAG, stream: bool, max_iterations: int = 1) -> AgenticRAGResult:
    if not stream:
        return await agent.search("q?", max_iterations=max_iterations)
    events = [e async for e in agent.search_stream("q?", max_iterations=max_iterations)]
    assert events[-1].event_type == "done"
    return events[-1].result


DOWN = ConnectionError(INTERNAL_DETAIL)


def _assert_no_leak(result: AgenticRAGResult) -> None:
    assert "db.internal" not in result.model_dump_json()
    assert result.answer != "{}"


@pytest.mark.parametrize("stream", [False, True])
async def test_model_down(monkeypatch, stream) -> None:
    result = await _run(_agent(monkeypatch, [DOWN, DOWN]), stream, max_iterations=3)

    assert result.degraded is True
    assert result.degradation_reason == "model_unavailable"
    assert result.answer.startswith("The language model is unavailable")
    _assert_no_leak(result)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("replies", [[_think(), DOWN], [_think(), _evaluate(answer=""), DOWN]])
async def test_model_down_after_retrieval_keeps_best_effort_context(
    monkeypatch, stream, replies
) -> None:
    result = await _run(_agent(monkeypatch, replies), stream)

    assert result.degraded is True
    assert result.degradation_reason == "model_unavailable"
    assert PASSAGE in result.answer
    assert "Spend ceiling" not in result.answer
    _assert_no_leak(result)


@pytest.mark.parametrize("bad", ["", "  ", "{}"])
async def test_empty_answer_reply_is_a_model_failure(monkeypatch, bad) -> None:
    agent = _agent(monkeypatch, [_think(), _evaluate(answer=""), bad])

    result = await _run(agent, stream=False)

    assert result.degradation_reason == "model_unavailable"
    _assert_no_leak(result)


async def test_refused_reply_is_a_model_failure(monkeypatch) -> None:
    refusal = MagicMock(stop_reason="refusal", content=[])

    result = await _run(_agent(monkeypatch, [refusal]), stream=False)

    assert result.degradation_reason == "model_unavailable"


@pytest.mark.parametrize("final", ["{}", {}, None])
async def test_empty_final_answer_is_not_returned(monkeypatch, final) -> None:
    agent = _agent(monkeypatch, [_think(), _evaluate(answer=final), "110.00 USD"])

    result = await _run(agent, stream=False)

    assert result.answer == "110.00 USD"


@pytest.mark.parametrize("stream", [False, True])
async def test_search_tool_raising(monkeypatch, stream) -> None:
    agent = _agent(monkeypatch, [_think(), _evaluate(0.0, "")], tools=_tools(error=DOWN))

    result = await _run(agent, stream)

    assert result.degraded is True
    assert result.degradation_reason == "search_unavailable"
    assert result.answer.startswith("Document search is unavailable")
    _assert_no_leak(result)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "action", ["search_vectors", "search_bm25", "search_hybrid", "lookup_metadata"]
)
async def test_database_down_behind_real_tools(monkeypatch, stream, action) -> None:
    """RagTools catches database errors itself, so the agent must still learn of them."""
    db = MagicMock(execute=AsyncMock(side_effect=DOWN))
    think = json.dumps(
        {
            "thought": "t",
            "action": action,
            "action_input": {"query": "q", "doc_id": "00000000-0000-0000-0000-000000000001"},
        }
    )
    agent = _agent(monkeypatch, [think, _evaluate(0.0, "")], tools=RagTools(db=db))

    with (
        patch("app.services.embedder.embed", AsyncMock(return_value=[0.1] * 768)),
        patch("app.services.vector_search.nearest_records", AsyncMock(side_effect=DOWN)),
    ):
        result = await _run(agent, stream)

    assert result.degradation_reason == "search_unavailable"
    _assert_no_leak(result)


async def test_malformed_id_from_the_model_is_not_an_outage(monkeypatch) -> None:
    think = json.dumps(
        {"thought": "t", "action": "lookup_metadata", "action_input": {"doc_id": "not-an-id"}}
    )
    agent = _agent(monkeypatch, [think, _evaluate(0.0, "")], tools=RagTools(db=MagicMock()))

    result = await _run(agent, stream=False)

    assert result.degradation_reason == "empty_retrieval"


async def test_one_failed_search_leg_is_not_an_outage(monkeypatch) -> None:
    hit = SearchResult(doc_id="d1", chunk_id="c1", content=PASSAGE, score=0.9)
    tools = RagTools(db=MagicMock(execute=AsyncMock(side_effect=DOWN)))
    tools.search_vectors = AsyncMock(return_value=[hit])  # type: ignore[method-assign]
    agent = _agent(monkeypatch, [_think(), _evaluate()], tools=tools)

    result = await _run(agent, stream=False)

    assert result.degraded is False
    assert result.answer == "110.00 USD"


async def test_later_tool_results_clear_an_earlier_failure(monkeypatch) -> None:
    tools = _tools()
    tools.search_bm25 = AsyncMock(side_effect=DOWN)
    replies = [_think("search_bm25"), _evaluate(0.0, ""), _think(), _evaluate()]
    agent = _agent(monkeypatch, replies, tools=tools)

    result = await _run(agent, stream=False, max_iterations=2)

    assert result.degraded is False
    assert result.answer == "110.00 USD"


async def test_three_failures_read_differently(monkeypatch) -> None:
    none_found = await _run(
        _agent(monkeypatch, [_think(), _evaluate(0.0, "")], tools=_tools(results=[])), False
    )
    model = await _run(_agent(monkeypatch, [DOWN]), False)
    search = await _run(
        _agent(monkeypatch, [_think(), _evaluate(0.0, "")], tools=_tools(error=DOWN)), False
    )

    assert len({none_found.answer, model.answer, search.answer}) == 3
    assert none_found.degradation_reason == "empty_retrieval"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "replies",
    [
        [_think(), DOWN, "110.00 USD"],  # confidence check fails
        [_think(), _evaluate(0.1, ""), DOWN, "110.00 USD"],  # second planning step fails
    ],
)
async def test_answer_model_still_answers_when_the_planning_model_fails(
    monkeypatch, stream, replies
) -> None:
    result = await _run(_agent(monkeypatch, replies), stream, max_iterations=3)

    assert result.answer == "110.00 USD"
    assert result.degraded is False
    assert len(result.reasoning_trace) == 1  # the search that ran stays in the trace


async def test_a_later_search_that_finds_nothing_is_not_an_outage(monkeypatch) -> None:
    tools = _tools(results=[])
    tools.search_bm25 = AsyncMock(side_effect=DOWN)
    replies = [_think("search_bm25"), _evaluate(0.0, ""), _think(), _evaluate(0.0, "")]

    result = await _run(_agent(monkeypatch, replies, tools=tools), False, max_iterations=2)

    assert result.degradation_reason == "empty_retrieval"


async def test_a_metadata_lookup_does_not_hide_a_failed_search(monkeypatch) -> None:
    tools = _tools(error=DOWN)
    tools.failures = 0
    tools.lookup_metadata = AsyncMock(return_value={})
    replies = [_think(), _evaluate(0.0, ""), _think("lookup_metadata"), _evaluate(0.0, "")]

    result = await _run(_agent(monkeypatch, replies, tools=tools), False, max_iterations=2)

    assert result.degradation_reason == "search_unavailable"


async def test_an_empty_graph_search_does_not_hide_a_failed_search(monkeypatch) -> None:
    # With graph search off, or no match in its store, the tool returns before it reads the database.
    from app.config import settings

    monkeypatch.setattr(settings, "graph_retrieval_enabled", False)
    db = MagicMock()
    db.execute = AsyncMock(side_effect=DOWN)
    db.rollback = AsyncMock()
    replies = [_think("search_bm25"), _evaluate(0.0, ""), _think("search_graph"), _evaluate(0.0, "")]

    result = await _run(
        _agent(monkeypatch, replies, tools=RagTools(db=db)), False, max_iterations=2
    )

    assert result.degradation_reason == "search_unavailable"
