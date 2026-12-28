"""Hard spend cap for a live model run, enforced on the HTTP client.

The app's own traces cannot do this: the typed extraction path returns a Pydantic object with
no usage, and SDK and Instructor retries never show up in a trace. HTTP hooks see every attempt.

Before a request leaves, its worst possible price is added to the ledger on disk. A request that
could pass the cap is refused. When the response reports its usage, the real price replaces the
worst case. An attempt with no readable usage (timeout, 5xx) stays counted at its worst case.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.cost_tracker import COST_PER_1K_TOKENS

# US-only inference costs 1.1x, and a workspace can default to it.
US_ONLY = Decimal("1.1")
# Tokens the API adds itself: the tool-use system prompt (285 on Sonnet 5.6) and message framing.
OVERHEAD_TOKENS = 1000
RETRYABLE = {408, 409, 429}


class SpendStopError(RuntimeError):
    """The guard refused a request. Nothing was sent."""


def worst_case_usd(payload: dict[str, Any], body_bytes: int) -> Decimal:
    """Upper bound for one request: a token is never shorter than one byte of the body."""
    price = COST_PER_1K_TOKENS[payload["model"]]
    tokens_in = Decimal(body_bytes + OVERHEAD_TOKENS) * price["cache_write_1h"]
    return (tokens_in + Decimal(payload["max_tokens"]) * price["output"]) * US_ONLY / 1000


def price_usage(model: str, usage: dict[str, Any] | None) -> Decimal | None:
    """List price of a response, or None when any part of it has no known price."""
    price = COST_PER_1K_TOKENS.get(model)
    if not price or "cache_read" not in price or not usage or usage.get("server_tool_use"):
        return None
    if usage.get("input_tokens") is None or usage.get("output_tokens") is None:
        return None
    written = usage.get("cache_creation_input_tokens") or 0
    one_hour = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    total = (
        usage["input_tokens"] * price["input"]
        + usage["output_tokens"] * price["output"]
        + (written - one_hour) * price["cache_write_5m"]
        + one_hour * price["cache_write_1h"]
        + (usage.get("cache_read_input_tokens") or 0) * price["cache_read"]
    )
    return total * (US_ONLY if usage.get("inference_geo") == "us" else 1) / 1000


class SpendGuard:
    """Request and response hooks for one run. The ledger file carries spend across runs."""

    def __init__(self, model: str, max_usd: Decimal, ledger: Path, raw_dir: Path) -> None:
        self.model = model
        self.max_usd = max_usd
        self.ledger = ledger
        self.raw_dir = raw_dir
        self.case_id: str | None = None
        self.calls: list[dict[str, Any]] = []
        self.stopped: str | None = None
        self.counted = Decimal("0")
        self._open: dict[int, tuple[dict[str, Any], Decimal]] = {}
        if ledger.exists():
            saved = json.loads(ledger.read_text())
            if saved["model"] != model or Decimal(saved["max_usd"]) != max_usd:
                raise ValueError(f"ledger {ledger} belongs to another model or cap")
            self.counted = Decimal(saved["counted_usd"])

    @property
    def hooks(self) -> dict[str, list[Any]]:
        return {"request": [self._on_request], "response": [self._on_response]}

    def reserve(self, payload: dict[str, Any], body_bytes: int) -> Decimal:
        """Count the worst case for this request, or stop the run."""
        if self.stopped:
            raise SpendStopError(self.stopped)
        price = COST_PER_1K_TOKENS.get(self.model, {})
        if payload.get("model") != self.model or "cache_read" not in price:
            self._stop(f"unpriced call to {payload.get('model')!r} refused")
        if payload.get("stream") or not payload.get("max_tokens"):
            self._stop("unpriced call refused: streaming, or no max_tokens")
        worst = worst_case_usd(payload, body_bytes)
        if self.counted + worst > self.max_usd:
            self._stop(
                f"cap: {self.counted:.4f} USD counted, the next call could cost {worst:.4f}, "
                f"the limit is {self.max_usd}"
            )
        self._count(worst)
        return worst

    def _stop(self, reason: str) -> None:
        self.stopped = reason
        raise SpendStopError(reason)

    def _count(self, usd: Decimal) -> None:
        self.counted += usd
        record = {
            "model": self.model,
            "max_usd": str(self.max_usd),
            "counted_usd": str(self.counted),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        temporary = self.ledger.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, indent=2))
        temporary.replace(self.ledger)

    def _save(self, call: dict[str, Any]) -> None:
        path = self.raw_dir / f"{call['call']:04d}.json"
        path.write_text(json.dumps(call, indent=2, ensure_ascii=False))

    async def _on_request(self, request: Any) -> None:
        if not request.url.path.endswith("/v1/messages"):
            self._stop(f"unpriced call to {request.url.path} refused")
        payload = json.loads(request.content)
        worst = self.reserve(payload, len(request.content))
        # No headers here: they hold the API key.
        call = {
            "call": len(self.calls) + 1,
            "case_id": self.case_id,
            "sent_at": datetime.now(UTC).isoformat(),
            "request_body": payload,
            "counted_usd": str(worst),
            "measured_usd": None,
            "status": None,
            "request_id": None,
            "response_body": None,
        }
        self.calls.append(call)
        self._open[id(request)] = (call, worst)
        self._save(call)

    async def _on_response(self, response: Any) -> None:
        call, worst = self._open.pop(id(response.request))
        call["status"] = response.status_code
        call["request_id"] = response.headers.get("request-id")
        await response.aread()
        call["received_at"] = datetime.now(UTC).isoformat()
        call["response_body"] = response.text
        if response.is_success:
            self._settle(call, worst)
        elif response.status_code < 500 and response.status_code not in RETRYABLE:
            self.stopped = f"request rejected with HTTP {response.status_code}"
        self._save(call)

    def _settle(self, call: dict[str, Any], worst: Decimal) -> None:
        try:
            body = json.loads(call["response_body"])
            actual = price_usage(self.model, body["usage"]) if body["model"] == self.model else None
        except (ValueError, KeyError, TypeError):
            actual = None
        if actual is None:
            self.stopped = f"unpriced response to call {call['call']}"
            return
        call["measured_usd"] = call["counted_usd"] = str(actual)
        self._count(actual - worst)
