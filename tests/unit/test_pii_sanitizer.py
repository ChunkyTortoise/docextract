from __future__ import annotations

import random
import re
import time

import pytest

from app.services.guardrails import PiiDetector
from app.services.pii_sanitizer import sanitize_for_trace, sanitize_string

# The plain patterns. Their output is the one to keep. The email one takes quadratic time.
_PLAIN_EMAIL = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_PIECES = ["a", "a", "a", "1", ".", ".", "-", "_", "%", "+", "@", "@", " ", "é", "a@a.aa"]


def _random_strings(count: int):
    generator = random.Random(20261227)
    for _ in range(count):
        yield "".join(generator.choices(_PIECES, k=generator.randint(0, 16)))


def test_sanitize_string_redacts_supported_pii_patterns() -> None:
    text = (
        "SSN 123-45-6789, card 4111-1111-1111-1111, "
        "phone (555) 867-5309, email user@example.com"
    )

    sanitized = sanitize_string(text)

    assert "123-45-6789" not in sanitized
    assert "4111-1111-1111-1111" not in sanitized
    assert "(555) 867-5309" not in sanitized
    assert "user@example.com" not in sanitized
    assert "[SSN]" in sanitized
    assert "[CC]" in sanitized
    assert "[PHONE]" in sanitized
    assert "[EMAIL]" in sanitized


def test_sanitize_for_trace_recurses_through_dicts_and_lists() -> None:
    payload = {
        "customer": {
            "email": "buyer@example.com",
            "contacts": ["clean", "555-867-5309"],
        },
        "notes": [{"ssn": "123-45-6789"}],
    }

    sanitized = sanitize_for_trace(payload)

    assert sanitized["customer"]["email"] == "[EMAIL]"
    assert sanitized["customer"]["contacts"] == ["clean", "[PHONE]"]
    assert sanitized["notes"][0]["ssn"] == "[SSN]"


def test_sanitize_for_trace_leaves_non_string_values_unchanged() -> None:
    payload = {"count": 3, "ok": True, "amount": 12.5}

    assert sanitize_for_trace(payload) == payload


def test_sanitize_for_trace_handles_none() -> None:
    assert sanitize_for_trace(None) is None


def test_emails_are_redacted_exactly_as_the_plain_pattern_does() -> None:
    # No piece holds enough digits for the other patterns once a few are joined.
    cases = [t for t in _random_strings(20_000) if len(re.findall(r"\d", t)) < 7]

    assert [t for t in cases if sanitize_string(t) != _PLAIN_EMAIL.sub("[EMAIL]", t)] == []
    assert sum(bool(_PLAIN_EMAIL.search(t)) for t in cases) > 1000


def test_a_second_email_can_start_where_the_first_one_ended() -> None:
    assert sanitize_string("a@b.com.x@y.com") == "[EMAIL][EMAIL]"


def test_the_extraction_check_finds_the_same_emails() -> None:
    cases = [t for t in _random_strings(20_000) if len(re.findall(r"\d", t)) < 7]

    found = [bool(PiiDetector().scan({"value": t})) for t in cases]

    assert found == [bool(_PLAIN_EMAIL.search(t)) for t in cases]


@pytest.mark.parametrize("piece", ["a", "1", ".", "-", "a.", "@", "a@a@a@", "a@" + "a" * 20])
def test_a_long_run_is_redacted_in_time(piece: str) -> None:
    text = (piece * 200_000)[:200_000]
    start = time.perf_counter()

    sanitize_string(text)
    PiiDetector().scan({"value": text})

    assert time.perf_counter() - start < 5.0
