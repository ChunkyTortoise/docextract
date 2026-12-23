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
