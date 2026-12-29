"""LLM call tracer for observability. Dual-mode: DB or in-memory."""

from __future__ import annotations

import hashlib
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.langsmith_tracing import emit_rag_trace  # noqa: E402
from app.observability import emit_llm_metrics  # noqa: E402 — circular-safe lazy import

logger = logging.getLogger(__name__)

# In-memory store for test/eval mode
_in_memory_traces: list[dict] = []


@dataclass
class TraceContext:
    """Holds mutable state during a traced LLM call."""

    model: str
    operation: str
    request_id: str | None
    prompt_hash: str | None
    _start_time: float = field(default_factory=time.monotonic, init=False)
    _input_tokens: int | None = None
    _output_tokens: int | None = None
    _confidence: float | None = None
    _retries: int = 0
    _status: str = "success"
    _error_message: str | None = None
    _cache_creation_tokens: int | None = None
    _cache_read_tokens: int | None = None
    _output_text: str | None = None

    def record_response(self, response: Any) -> None:
        """Extract token counts, cache stats, and output text from Anthropic response."""
        try:
            usage = getattr(response, "usage", None)
            if usage:
                self._input_tokens = getattr(usage, "input_tokens", None)
                self._output_tokens = getattr(usage, "output_tokens", None)
                self._cache_creation_tokens = getattr(usage, "cache_creation_input_tokens", None)
                self._cache_read_tokens = getattr(usage, "cache_read_input_tokens", None)
        except Exception:
            pass
        # Capture text output for Langfuse generations (sanitized at emit time).
        try:
            content = getattr(response, "content", None)
            if content:
                parts = [
                    getattr(block, "text", "")
                    for block in content
                    if getattr(block, "type", None) == "text"
                ]
                self._output_text = "".join(parts) or None
        except Exception:
            pass

    def record_error(self, e: Exception) -> None:
        """Record an error."""
        self._status = "error"
        self._error_message = str(e)[:500]

    def set_confidence(self, confidence: float) -> None:
        """Set extraction confidence."""
        self._confidence = confidence

    @property
    def latency_ms(self) -> int:
        return int((time.monotonic() - self._start_time) * 1000)

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "operation": self.operation,
            "request_id": self.request_id,
            "prompt_hash": self.prompt_hash,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "latency_ms": self.latency_ms,
            "confidence": self._confidence,
            "retries": self._retries,
            "status": self._status,
            "error_message": self._error_message,
            "cache_creation_tokens": self._cache_creation_tokens,
            "cache_read_tokens": self._cache_read_tokens,
        }


@asynccontextmanager
async def trace_llm_call(
    db: AsyncSession | None,
    model: str,
    operation: str,
    request_id: str | None = None,
    prompt_text: str | None = None,
):
    """Async context manager that times and records an LLM call.

    Usage:
        async with trace_llm_call(db, "claude-sonnet-4-6", "extract") as ctx:
            response = await client.messages.create(...)
            ctx.record_response(response)

    If db is None, stores trace in-memory (for tests/eval).
    """
    prompt_hash = hash_prompt(prompt_text) if prompt_text else None
    ctx = TraceContext(
        model=model,
        operation=operation,
        request_id=request_id,
        prompt_hash=prompt_hash,
    )

    try:
        yield ctx
    except Exception as e:
        ctx.record_error(e)
        raise
    finally:
        emit_llm_metrics(ctx)
        emit_rag_trace(ctx)
        _emit_langfuse(ctx, operation, prompt_text)
        trace_data = ctx.to_dict()
        if db is not None:
            await _persist_trace(db, trace_data)
        else:
            _in_memory_traces.append(trace_data)


def _emit_langfuse(ctx: TraceContext, operation: str, prompt_text: str | None) -> None:
    """Emit a Langfuse trace + generation for this call.

    No-op when Langfuse is disabled (LANGFUSE_ENABLED=false / no client). The
    lazy import mirrors emit_llm_metrics to stay circular-safe. Never raises:
    tracing must not break the main flow. Input/output are sanitized inside the
    langfuse_* helpers via sanitize_for_trace.
    """
    try:
        from app.observability import (
            get_langfuse,
            langfuse_end,
            langfuse_generation,
            langfuse_trace,
        )

        if get_langfuse() is None:
            return

        trace = langfuse_trace(
            operation,
            session_id=ctx.request_id,
            metadata={"request_id": ctx.request_id, "status": ctx._status},
        )
        if trace is None:
            return

        usage = None
        if ctx._input_tokens is not None or ctx._output_tokens is not None:
            usage = {
                "input": ctx._input_tokens or 0,
                "output": ctx._output_tokens or 0,
            }

        try:
            langfuse_generation(
                trace,
                operation,
                model=ctx.model,
                input=prompt_text,
                output=ctx._output_text,
                usage=usage,
                metadata={
                    "latency_ms": ctx.latency_ms,
                    "status": ctx._status,
                    "confidence": ctx._confidence,
                    "cache_read_tokens": ctx._cache_read_tokens,
                    "cache_creation_tokens": ctx._cache_creation_tokens,
                    "cost_usd": _call_cost_usd(ctx),
                },
            )
        finally:
            langfuse_end(trace)
    except Exception:
        pass  # Tracing must never break the main flow


def _call_cost_usd(ctx: TraceContext) -> float | None:
    """USD cost of this call from the pricing table; None when unknown/untokenized."""
    if ctx._input_tokens is None and ctx._output_tokens is None:
        return None
    try:
        from app.services.cost_tracker import CostTracker

        cost = CostTracker().compute_cost(
            model=ctx.model,
            input_tokens=ctx._input_tokens or 0,
            output_tokens=ctx._output_tokens or 0,
            operation=ctx.operation,
            latency_ms=float(ctx.latency_ms),
        )
        return float(cost.total_cost_usd)
    except Exception:
        return None  # Unknown model or pricing gap must not break tracing


async def _persist_trace(db: AsyncSession, data: dict) -> None:
    """Persist a trace to the database.

    The trace is committed here unless the caller has a transaction open. Left open, it would
    stay open through the caller's next model call.
    """
    import uuid

    from app.models.llm_trace import LLMTrace

    own_transaction = not db.in_transaction()
    try:
        trace = LLMTrace(
            id=str(uuid.uuid4()),
            trace_id=data.get("request_id"),
            request_id=data.get("request_id"),
            model=data["model"],
            operation=data["operation"],
            input_tokens=data.get("input_tokens"),
            output_tokens=data.get("output_tokens"),
            latency_ms=data.get("latency_ms"),
            confidence=data.get("confidence"),
            retries=data.get("retries", 0),
            prompt_hash=data.get("prompt_hash"),
            status=data.get("status", "success"),
            error_message=data.get("error_message"),
        )
        # SAVEPOINT: a failed flush rolls back only this insert. Without it the shared
        # session is left in a failed state (PendingRollbackError) and every later
        # query by the caller breaks.
        async with db.begin_nested():
            db.add(trace)
    except Exception:
        logger.debug("trace persistence failed; continuing without it", exc_info=True)
    if not own_transaction:
        return
    try:
        await db.commit()
    except Exception:
        logger.warning("could not commit a trace; continuing without it", exc_info=True)
        try:
            await db.rollback()
        except Exception:
            logger.warning("could not roll back after a failed trace", exc_info=True)


def hash_prompt(text: str) -> str:
    """MD5 hash of prompt text, first 16 chars for change detection."""
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()[:16]


def get_in_memory_traces() -> list[dict]:
    """Get all in-memory traces (for testing)."""
    return list(_in_memory_traces)


def clear_in_memory_traces() -> None:
    """Clear in-memory traces (for testing)."""
    _in_memory_traces.clear()
