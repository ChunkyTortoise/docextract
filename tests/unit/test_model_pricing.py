"""Claude prices must match Anthropic's list prices and agree across modules.

Source: https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-23).
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.metrics import COST_PER_1M
from app.services.cost_tracker import COST_PER_1K_TOKENS, CostTracker

# USD per 1M tokens: (input, output)
LIST_PRICES_PER_1M = {
    "claude-sonnet-4-6": ("3", "15"),
    "claude-haiku-4-5": ("1", "5"),
    "claude-haiku-4-5-20251001": ("1", "5"),
    "claude-opus-4-6": ("5", "25"),
}


@pytest.mark.parametrize("model", LIST_PRICES_PER_1M)
def test_cost_tracker_matches_list_price(model):
    expected_input, expected_output = LIST_PRICES_PER_1M[model]
    assert COST_PER_1K_TOKENS[model]["input"] * 1000 == Decimal(expected_input)
    assert COST_PER_1K_TOKENS[model]["output"] * 1000 == Decimal(expected_output)


@pytest.mark.parametrize("model", LIST_PRICES_PER_1M)
def test_metrics_matches_list_price(model):
    expected_input, expected_output = LIST_PRICES_PER_1M[model]
    assert COST_PER_1M[model] == {
        "input": float(expected_input),
        "output": float(expected_output),
    }


def test_dashboard_savings_use_sonnet_to_haiku_price_ratio():
    """Sonnet 4.6 is 3x Haiku 4.5, so savings are twice the Haiku spend."""
    dashboard = pytest.importorskip("frontend.views.cost_dashboard")
    summary = {"claude-haiku-4-5-20251001": {"classify": {"total_cost": 0.10, "call_count": 5}}}
    assert dashboard._compute_weekly_savings(summary) == pytest.approx(0.20)


def test_metrics_and_cost_tracker_hold_the_same_prices():
    """Every model, Gemini included: https://ai.google.dev/gemini-api/docs/pricing."""
    assert COST_PER_1M == {
        model: {side: float(price * 1000) for side, price in prices.items()}
        for model, prices in COST_PER_1K_TOKENS.items()
    }
    assert COST_PER_1M["gemini-embedding-2"] == {"input": 0.20, "output": 0.0}
    assert COST_PER_1M["gemini-embedding-2-preview"] == {"input": 0.20, "output": 0.0}
    assert COST_PER_1M["gemini-embedding"] == {"input": 0.15, "output": 0.0}


def test_configured_models_have_a_price():
    from app.config import settings
    from app.services.embedder import EMBEDDING_MODEL

    configured = {*settings.extraction_models, *settings.classification_models, EMBEDDING_MODEL}
    assert configured <= set(COST_PER_1K_TOKENS)


def _trace(model: str) -> MagicMock:
    return MagicMock(
        model=model,
        operation="extract",
        status="success",
        latency_ms=10,
        input_tokens=1_000_000,
        output_tokens=0,
        confidence=0.9,
    )


async def _llm_metrics(*models: str):
    from app.api.metrics import get_llm_metrics

    result = MagicMock()
    result.scalars.return_value.all.return_value = [_trace(m) for m in models]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return await get_llm_metrics(hours=24, db=db, api_key=MagicMock())


@pytest.mark.asyncio
async def test_unknown_model_is_unpriced_not_free():
    response = await _llm_metrics("claude-sonnet-4-6", "mystery-model")
    costs = {m.model: m.estimated_cost_usd for m in response.by_model}
    assert costs == {"claude-sonnet-4-6": 3.0, "mystery-model": None}
    assert response.total_cost_usd == 3.0
    assert response.unpriced_models == ["mystery-model"]


@pytest.mark.asyncio
async def test_total_is_unknown_when_no_model_has_a_price():
    assert (await _llm_metrics("mystery-model")).total_cost_usd is None


@pytest.mark.asyncio
async def test_model_comparison_leaves_unknown_model_unpriced():
    row = MagicMock(model="mystery", operation="extract", avg_input=10, avg_output=5)
    row.avg_latency, row.call_count = 12, 1
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(fetchall=MagicMock(return_value=[row])))
    assert (await CostTracker().get_model_comparison(db))[0]["avg_cost"] is None


def test_eval_comparison_table_uses_the_shared_prices():
    from autoresearch.eval import CaseResult, model_comparison_table

    def cost(model: str):
        case = CaseResult("a", "invoice", 1.0, 1.0, 1.0, 0, True, model=model)
        case.input_tokens = case.output_tokens = 1000
        return model_comparison_table([case])[0]["est_cost_usd"]

    assert cost("claude-haiku-4-5") == pytest.approx(0.006)
    assert cost("mystery-model") is None


def test_cache_benchmark_uses_the_shared_prices_and_refuses_unknown_models():
    from scripts.bench_caching import _rates

    assert _rates("claude-haiku-4-5-20251001") == pytest.approx(
        {"input": 0.001, "output": 0.005, "cache_read": 0.0001, "cache_write": 0.00125}
    )
    with pytest.raises(ValueError, match="no price"):
        _rates("mystery-model")


def test_cache_benchmark_uses_the_listed_cache_prices():
    from scripts.bench_caching import _rates

    assert _rates("claude-sonnet-5-6") == pytest.approx(
        {"input": 0.002, "output": 0.010, "cache_read": 0.0001, "cache_write": 0.0025}
    )
