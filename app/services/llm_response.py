"""Model-aware helpers for Claude requests and responses."""

from __future__ import annotations

from typing import Any


class NoTextError(ValueError):
    """The response was refused or carries no text block."""


def text_of(response: Any) -> str:
    """Return the answer text, skipping thinking and other non-text blocks.

    Raises:
        NoTextError: On a refusal, or when no text block is present.
    """
    stop_reason = getattr(response, "stop_reason", None)
    parts = [
        block.text for block in response.content if isinstance(getattr(block, "text", None), str)
    ]
    if stop_reason == "refusal" or not parts:
        raise NoTextError(f"no usable text in response (stop_reason={stop_reason!r})")
    return "".join(parts)


def thinking_kwargs(model: str) -> dict[str, Any]:
    """Request kwargs that keep Haiku 5 from thinking, as Haiku 4.5 did not.

    Empty for every other model: some of them reject an explicit "disabled".
    """
    if model.startswith("claude-haiku-5"):
        return {"thinking": {"type": "disabled"}}
    return {}


# These think on every request, count thinking toward max_tokens, and answer a forced tool call
# with a 400. https://platform.claude.com/docs/en/models/sonnet-5-6/migration-guide
_ALWAYS_THINKING = (
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-opus-5-6",
)


def request_kwargs(model: str, *, max_tokens: int, typed: bool = False) -> dict[str, Any]:
    """Model-dependent request settings. *typed* marks a call whose answer is one tool call."""
    if not model.startswith(_ALWAYS_THINKING):
        return {"max_tokens": max_tokens, **thinking_kwargs(model)}
    kwargs: dict[str, Any] = {
        "max_tokens": max(max_tokens, 16000),
        "output_config": {"effort": "medium"},
    }
    if typed:
        # Instructor forces the tool unless a choice is given.
        kwargs["tool_choice"] = {"type": "auto"}
    return kwargs


def tool_instruction(model: str, tool_name: str) -> str:
    """System prompt suffix that replaces a forced tool call where the model rejects one."""
    if not model.startswith(_ALWAYS_THINKING):
        return ""
    return f"\n\nGive your answer by calling the `{tool_name}` tool exactly once, not as text."
