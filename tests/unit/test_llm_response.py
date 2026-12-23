"""Claude responses can open with a thinking block, so text is read by block, not position."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.graph_rag.extractor import EntityExtractor
from app.services.llm_response import NoTextError, text_of, thinking_kwargs
from app.services.rag_tools import RagTools, SearchResult

THINKING = SimpleNamespace(type="thinking", thinking="", signature="sig")


def _text(value: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=value)


def _response(*blocks, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason)


def test_text_of_skips_leading_thinking_block():
    assert text_of(_response(THINKING, _text("answer"))) == "answer"


def test_text_of_joins_text_blocks():
    assert text_of(_response(_text("a"), THINKING, _text("b"))) == "ab"


@pytest.mark.parametrize(
    "response",
    [
        _response(stop_reason="refusal"),
        _response(_text("partial"), stop_reason="refusal"),
        _response(THINKING, stop_reason="max_tokens"),
    ],
)
def test_text_of_raises_when_there_is_no_usable_answer(response):
    with pytest.raises(NoTextError):
        text_of(response)


def test_thinking_is_disabled_only_for_haiku_5():
    assert thinking_kwargs("claude-haiku-5-5") == {"thinking": {"type": "disabled"}}
    # Unchanged requests for everything else; some newer models reject "disabled".
    for model in ("claude-haiku-4-5-20251001", "claude-sonnet-4-6", "claude-sonnet-5-6"):
        assert thinking_kwargs(model) == {}


async def test_rerank_reads_text_after_thinking():
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=_response(THINKING, _text("[1, 0]")))
    results = [SearchResult(doc_id=c, content=c, score=0.5) for c in ("first", "second")]

    reranked = await RagTools(anthropic_client=client).rerank_results("q", results)

    assert [r.content for r in reranked] == ["second", "first"]


def test_graph_entities_use_configured_model_and_read_text_after_thinking():
    client = MagicMock()
    client.messages.create.return_value = _response(THINKING, _text("ORG|Acme"))
    with (
        patch("anthropic.Anthropic", return_value=client),
        patch("app.config.settings.classification_models", ["claude-haiku-5-5"]),
    ):
        entities = EntityExtractor(use_llm=True).extract_entities("Acme shipped.")

    assert [e.name for e in entities] == ["Acme"]
    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-haiku-5-5"
    assert kwargs["thinking"] == {"type": "disabled"}


def test_no_service_reads_a_claude_answer_by_position():
    services = Path(__file__).parents[2] / "app" / "services"
    # vision_extractor is pinned to Sonnet 4.6; the Gemini judge response has no thinking blocks.
    offenders = [
        f"{path.name}: {line.strip()}"
        for path in services.rglob("*.py")
        if path.name != "vision_extractor.py"
        for line in path.read_text().splitlines()
        if re.search(r"response\.content\[0\]", line) and path.name != "llm_judge.py"
    ]
    judge = (services / "llm_judge.py").read_text()

    assert offenders == []
    assert judge.count("response.content[0]") == 1
