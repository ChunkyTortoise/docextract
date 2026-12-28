"""Ten made-up invoice and order pairs, each with one planted problem (or none)."""

import json
from pathlib import Path

import pytest

from app.schemas.document_types import InvoiceSchema, LineItem, PurchaseOrderSchema
from app.services.invoice_matcher import compare

CASES_FILE = Path(__file__).resolve().parents[2] / "examples" / "invoice_po" / "cases.json"
IDS = [
    "clean",
    "price",
    "quantity_over",
    "quantity_short",
    "extra_charge",
    "missing_line",
    "size",
    "total",
    "currency",
    "units",
]
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))


def validated(schema, document):
    """Validate, and refuse a misspelled key that the schema would silently drop."""
    assert set(document) <= set(schema.model_fields)
    for item in document["line_items"]:
        assert set(item) <= set(LineItem.model_fields)
    return schema.model_validate(document)


def test_the_cases_are_the_ten_listed():
    assert [case["id"] for case in CASES] == IDS


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case_gives_the_expected_result(case):
    result = compare(
        validated(InvoiceSchema, case["invoice"]),
        validated(PurchaseOrderSchema, case["order"]),
    )
    expected = case["expected"]

    assert [line.status.value for line in result.lines] == expected["statuses"]
    assert str(result.extra_billed) == expected["extra_billed"]
    assert result.needs_review is expected["needs_review"]
    if expected["warning_contains"] is None:
        assert result.warnings == []
    else:
        assert any(expected["warning_contains"] in warning for warning in result.warnings)
