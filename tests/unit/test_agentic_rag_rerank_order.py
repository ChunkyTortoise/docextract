"""The order a rerank produces is the order the agent reads."""

from __future__ import annotations

from app.services.agentic_rag import AgenticRAG
from app.services.rag_tools import RagTools, SearchResult


class _Scripted(AgenticRAG):
    """Real agent and reranker; only the model's replies are scripted."""

    def __init__(self) -> None:
        super().__init__(tools=RagTools(), model_router=None)
        self.prompts: dict[str, str] = {}

    async def _call_llm(self, system, user, models, operation, state=None, db=None):
        self.prompts[operation] = user
        if operation == "rag_think":
            return (
                '{"action": "rerank_results", '
                '"action_input": {"query": "zebra migration", "top_k": 2, "alpha": 0.9}}'
            )
        return '{"confidence": 0.1}' if operation == "rag_evaluate" else "answer"

    async def _execute_tool(self, action, action_input, accumulated_results=None, **kwargs):
        if not accumulated_results:
            accumulated_results.extend(
                SearchResult(doc_id=name, chunk_id=name, content=text, score=score)
                for name, text, score in (
                    ("a", "alpha ledger totals", 0.9),
                    ("b", "beta shipping notes", 0.8),
                    ("c", "zebra migration report", 0.1),
                )
            )
        return await super()._execute_tool(
            action, action_input, accumulated_results=accumulated_results, **kwargs
        )


async def test_reranked_order_reaches_the_prompts_and_loses_nothing():
    agent = _Scripted()

    result = await agent.search("zebra migration", max_iterations=1)

    assert [r.doc_id for r in result.sources] == ["c", "a", "b"]
    for operation in ("rag_evaluate", "rag_answer"):
        prompt = agent.prompts[operation]
        assert prompt.index("zebra") < prompt.index("alpha") < prompt.index("beta")
