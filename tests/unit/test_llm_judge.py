"""Tests for LLM-as-judge evaluator — no real API calls."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.config import settings
from app.services.llm_judge import JudgeResult, LLMJudge, _parse_judge_json

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_text_block(text: str) -> MagicMock:
    block = MagicMock()
    block.text = text
    return block


def _make_response(text: str) -> MagicMock:
    response = MagicMock()
    response.content = [_make_text_block(text)]
    return response


def _judge_json(
    score: float = 0.8,
    reasoning: str = "looks good",
    passed: bool = True,
    evidence: list[str] | None = None,
    threshold: float = 0.7,
) -> str:
    return json.dumps(
        {
            "score": score,
            "reasoning": reasoning,
            "passed": passed,
            "evidence": evidence or ["supporting quote"],
            "threshold": threshold,
        }
    )


# ---------------------------------------------------------------------------
# Feature flag off — returns None
# ---------------------------------------------------------------------------


class TestFeatureFlagOff:
    @pytest.mark.asyncio
    async def test_returns_none_when_disabled(self):
        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = False
            judge = LLMJudge()
            result = await judge.evaluate(
                question="What is the total?",
                answer="The total is $100.",
                contexts=["Total: $100"],
                rubric="Score 1.0 if the answer matches the context value.",
            )
        assert result is None


# ---------------------------------------------------------------------------
# JudgeResult fields
# ---------------------------------------------------------------------------


class TestJudgeResultFields:
    @pytest.mark.asyncio
    @patch("app.services.llm_judge.AsyncAnthropic")
    async def test_returns_judge_result_with_correct_fields(self, mock_cls):
        client = MagicMock()
        mock_cls.return_value = client
        client.messages.create = AsyncMock(return_value=_make_response(_judge_json(0.85)))

        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            judge._client = client
            result = await judge.evaluate(
                question="What is the vendor?",
                answer="The vendor is Acme Corp.",
                contexts=["Vendor: Acme Corp"],
                rubric="Score 1.0 if vendor name matches.",
                threshold=0.7,
            )

        assert isinstance(result, JudgeResult)
        assert hasattr(result, "score")
        assert hasattr(result, "reasoning")
        assert hasattr(result, "passed")
        assert hasattr(result, "evidence")
        assert hasattr(result, "threshold")

    @pytest.mark.asyncio
    @patch("app.services.llm_judge.AsyncAnthropic")
    async def test_score_is_float_between_0_and_1(self, mock_cls):
        client = MagicMock()
        mock_cls.return_value = client
        client.messages.create = AsyncMock(return_value=_make_response(_judge_json(0.9)))

        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            judge._client = client
            result = await judge.evaluate("q", "a", ["ctx"], "rubric")

        assert isinstance(result.score, float)
        assert 0.0 <= result.score <= 1.0


# ---------------------------------------------------------------------------
# passed flag
# ---------------------------------------------------------------------------


class TestPassedFlag:
    @pytest.mark.asyncio
    @patch("app.services.llm_judge.AsyncAnthropic")
    async def test_passed_true_when_score_above_threshold(self, mock_cls):
        client = MagicMock()
        mock_cls.return_value = client
        client.messages.create = AsyncMock(
            return_value=_make_response(_judge_json(score=0.85, passed=True, threshold=0.7))
        )

        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            judge._client = client
            result = await judge.evaluate("q", "a", ["ctx"], "rubric", threshold=0.7)

        assert result.passed is True

    @pytest.mark.asyncio
    @patch("app.services.llm_judge.AsyncAnthropic")
    async def test_passed_false_when_score_below_threshold(self, mock_cls):
        client = MagicMock()
        mock_cls.return_value = client
        # API returns passed=False for score 0.5
        client.messages.create = AsyncMock(
            return_value=_make_response(_judge_json(score=0.5, passed=False, threshold=0.7))
        )

        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            judge._client = client
            result = await judge.evaluate("q", "a", ["ctx"], "rubric", threshold=0.7)

        assert result.passed is False

    @pytest.mark.asyncio
    @patch("app.services.llm_judge.AsyncAnthropic")
    async def test_passed_derived_from_score_if_not_in_json(self, mock_cls):
        """If the API omits 'passed', it is derived from score >= threshold."""
        client = MagicMock()
        mock_cls.return_value = client
        # JSON without 'passed' key
        raw = json.dumps({"score": 0.8, "reasoning": "ok", "evidence": ["q"], "threshold": 0.7})
        client.messages.create = AsyncMock(return_value=_make_response(raw))

        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            judge._client = client
            result = await judge.evaluate("q", "a", ["ctx"], "rubric", threshold=0.7)

        assert result.passed is True  # 0.8 >= 0.7


# ---------------------------------------------------------------------------
# Graceful degradation
# ---------------------------------------------------------------------------


class TestGracefulDegradation:
    @pytest.mark.asyncio
    async def test_returns_none_on_api_error(self):
        with patch("app.services.llm_judge.settings") as mock_settings:
            mock_settings.llm_judge_enabled = True
            mock_settings.anthropic_api_key = "test-key"
            mock_settings.classification_models = ["claude-haiku-4-5-20251001"]

            judge = LLMJudge()
            mock_client = MagicMock()
            mock_client.messages.create = AsyncMock(side_effect=Exception("API error"))
            judge._claude_client = mock_client
            judge._get_gemini_client = MagicMock(return_value=None)

            result = await judge.evaluate("q", "a", ["ctx"], "rubric")

        assert result is None
        mock_client.messages.create.assert_awaited_once()


# ---------------------------------------------------------------------------
# Replies without a usable score
# ---------------------------------------------------------------------------


UNSCORED_REPLIES = [
    '{"reasoning": "no score given", "passed": true, "evidence": []}',
    '{"score": null, "reasoning": "r", "evidence": []}',
    '{"score": "high", "reasoning": "r", "evidence": []}',
    '{"score": true, "reasoning": "r", "evidence": []}',
    '{"score": NaN, "reasoning": "r", "evidence": []}',
    '{"score": Infinity, "reasoning": "r", "evidence": []}',
    "not json",
]


class TestUnscoredReply:
    @staticmethod
    def _judge(monkeypatch, *, claude_reply: str, gemini_reply: str | None = None) -> LLMJudge:
        monkeypatch.setattr(settings, "llm_judge_enabled", True)
        judge = LLMJudge()
        judge._claude_client = MagicMock()
        judge._claude_client.messages.create = AsyncMock(return_value=_make_response(claude_reply))
        gemini = None
        if gemini_reply is not None:
            gemini = MagicMock()
            gemini.generate = AsyncMock(return_value=_make_response(gemini_reply))
        monkeypatch.setattr(judge, "_get_gemini_client", lambda: gemini)
        return judge

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", UNSCORED_REPLIES)
    async def test_claude_reply_without_usable_score_is_a_failed_call(self, monkeypatch, reply):
        judge = self._judge(monkeypatch, claude_reply=reply)

        assert await judge.evaluate("q", "a", ["ctx"], "rubric") is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", UNSCORED_REPLIES)
    async def test_gemini_reply_without_usable_score_falls_back_to_claude(
        self, monkeypatch, reply
    ):
        judge = self._judge(monkeypatch, gemini_reply=reply, claude_reply=_judge_json(0.8))

        result = await judge.evaluate("q", "a", ["ctx"], "rubric")

        assert result is not None
        assert result.score == 0.8
        assert result.judge_model == settings.classification_models[0]

    @pytest.mark.asyncio
    async def test_zero_is_a_usable_score(self, monkeypatch):
        judge = self._judge(
            monkeypatch,
            gemini_reply=_judge_json(0.0, passed=False),
            claude_reply=_judge_json(0.8),
        )

        result = await judge.evaluate("q", "a", ["ctx"], "rubric")

        assert result is not None
        assert result.score == 0.0
        judge._claude_client.messages.create.assert_not_awaited()


# ---------------------------------------------------------------------------
# _parse_judge_json
# ---------------------------------------------------------------------------


class TestParseJudgeJson:
    def test_direct_json(self):
        raw = '{"score": 0.9, "reasoning": "r", "passed": true, "evidence": [], "threshold": 0.7}'
        result = _parse_judge_json(raw)
        assert result["score"] == 0.9
        assert result["passed"] is True

    def test_json_in_code_fence(self):
        raw = '```json\n{"score": 0.7, "reasoning": "ok", "passed": true, "evidence": [], "threshold": 0.7}\n```'
        result = _parse_judge_json(raw)
        assert result["score"] == 0.7

    def test_invalid_returns_empty_dict(self):
        result = _parse_judge_json("not json")
        assert result == {}
