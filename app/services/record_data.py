"""The data of a record as it reads now: the extraction with corrections laid over it."""

from __future__ import annotations

import math
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.schemas.document_types import DOCUMENT_TYPE_MAP
from app.services.pii_sanitizer import redact_pii


def _typed(document_type: str, corrections: dict[str, Any]) -> dict[str, Any]:
    """Turn numbers that were typed as text back into numbers, so "110" reads as 110.0.

    The review page sends every edited field as a string. A value that is not a
    finite number stays as the reviewer wrote it.
    """
    schema = DOCUMENT_TYPE_MAP.get(document_type)
    typed = dict(corrections)
    for name, value in corrections.items():
        field = schema.model_fields.get(name) if schema else None
        if field is not None and isinstance(value, str):
            try:
                number: Any = TypeAdapter(field.annotation).validate_python(value)
            except ValidationError:
                continue
            if isinstance(number, int | float) and math.isfinite(number):
                typed[name] = number
    return typed


def current_data(record: Any, *, redact: bool) -> dict[str, Any]:
    """Return the record's data with the reviewer's corrections laid over it.

    Reviewers store only the fields they changed, and null means they cleared one.
    The stored record is not changed.
    """
    data = record.extracted_data
    corrections = getattr(record, "corrected_data", None)
    if corrections:
        # Redact before typing: redaction reads text only, so a value that had
        # already become a number would get through.
        if redact:
            corrections = redact_pii(corrections)
        data = {**(data or {}), **_typed(record.document_type, corrections)}
    return redact_pii(data) if redact else data
