"""Records that must go to review: missing totals and numbers, and lines that do not add up.

Invariants of the line sum:
  * a lost or invented line beyond the 0.02 tolerance is never accepted unless the tax or
    the discount is exactly that large;
  * tax or discount that explains the gap never fails a record;
  * without every line total there is no sum, so the rule says nothing.
"""

import pytest

from app.services.validator import validate


def rules(doc_type, data):
    result = validate(doc_type, data, confidence=0.99)
    return {(e.field_path, e.error_type) for e in result.errors}, result


def invoice(*totals, **header):
    lines = [{"total": t} for t in totals]
    return {"invoice_number": "A-1", "total_amount": 100.0, "line_items": lines, **header}


@pytest.mark.parametrize(
    ("doc_type", "data", "name"),
    [
        ("invoice", {"invoice_number": "A-1"}, "total_amount"),
        ("invoice", {"invoice_number": "A-1", "total_amount": None}, "total_amount"),
        ("invoice", {"total_amount": 10.0}, "invoice_number"),
        ("invoice", {"invoice_number": "  ", "total_amount": 10.0}, "invoice_number"),
        ("receipt", {"receipt_number": "R-1", "items": []}, "total"),
        ("purchase_order", {"po_number": "P-1"}, "total_amount"),
    ],
)
def test_a_missing_value_goes_to_review_with_its_name(doc_type, data, name):
    found, result = rules(doc_type, data)
    assert (name, "MISSING_REQUIRED") in found
    assert result.needs_review and not result.is_valid
    assert f"{name} is missing" in [e.message for e in result.errors]


def test_a_total_of_zero_is_not_missing():
    found, result = rules("invoice", {"invoice_number": "A-1", "total_amount": 0.0})
    assert not found and not result.needs_review


@pytest.mark.parametrize("bad", ["100.00", [100.0], {"a": 1}, True, float("nan"), float("inf")])
@pytest.mark.parametrize(
    ("doc_type", "name"),
    [("invoice", "total_amount"), ("purchase_order", "total_amount"), ("receipt", "total")],
)
def test_a_total_that_is_no_number_goes_to_review(doc_type, name, bad):
    data = {"invoice_number": "A-1", name: bad}
    found, result = rules(doc_type, data)
    assert any(field == name for field, _ in found)
    assert result.needs_review


def test_malformed_values_do_not_crash_the_rules():
    junk = {
        "invoice_number": 7,
        "total_amount": "lots",
        "subtotal": "10",
        "tax_amount": [1],
        "discount_amount": {"x": 1},
        "invoice_date": 2024,
        "due_date": ["2024-01-01"],
        "line_items": [None, "row", {"total": "5", "quantity": "2"}],
        "items": "two",
        "total": "NaN",
    }
    for doc_type in ("invoice", "receipt", "purchase_order"):
        assert rules(doc_type, junk)[1].needs_review


@pytest.mark.parametrize(
    "data",
    [
        invoice(60.0, 40.0, subtotal=100.0),
        invoice(60.0, 40.02, subtotal=100.0),  # exactly the tolerance
        invoice(60.0, 40.0),  # no subtotal, the lines give the total
        invoice(60.0, 40.0, subtotal=100.0, tax_amount=8.0, total_amount=108.0),
        invoice(60.0, 40.0, tax_amount=8.0, total_amount=108.0),
        invoice(64.8, 43.2, subtotal=100.0, tax_amount=8.0, total_amount=108.0),  # tax in lines
        invoice(64.8, 43.2, tax_amount=8.0, total_amount=108.0),
        # Lines after the discount and with the tax, so they add up to the total.
        invoice(58.8, 39.2, subtotal=100.0, tax_amount=8.0, discount_amount=10.0, total_amount=98.0),
        invoice(60.0, 40.0, subtotal=100.0, discount_amount=10.0, total_amount=90.0),
        invoice(60.0, 40.0, subtotal=90.0, discount_amount=10.0, total_amount=90.0),
        invoice(60.0, 40.0, subtotal=90.0, discount_amount=-10.0, total_amount=100.0),
        invoice(60.0, 40.0, discount_amount=10.0, total_amount=90.0),
        invoice(60.0, 40.0, discount_amount=10.0, tax_amount=7.2, total_amount=97.2),
        invoice(60.0, 40.0, -10.0, subtotal=100.0, discount_amount=10.0, total_amount=90.0),
        invoice(60.0, None, subtotal=500.0, total_amount=500.0),  # a line total is missing
        invoice(subtotal=500.0, total_amount=500.0),  # no lines
    ],
)
def test_lines_that_add_up_or_cannot_be_added_pass(data):
    found, _ = rules("invoice", data)
    assert ("line_items", "LINE_SUM_MISMATCH") not in found


@pytest.mark.parametrize(
    "data",
    [
        invoice(60.0, subtotal=100.0),  # a lost line
        invoice(60.0, 40.03, subtotal=100.0),  # just past the tolerance
        invoice(60.0, 40.0, 25.0, subtotal=100.0),  # an invented line
        invoice(60.0, total_amount=100.0),
        invoice(60.0, subtotal=100.0, tax_amount=8.0, total_amount=108.0),
        invoice(60.0, tax_amount=8.0, total_amount=108.0),
        invoice(60.0, subtotal=100.0, discount_amount=10.0, total_amount=90.0),
        invoice(60.0, discount_amount=10.0, total_amount=90.0),
        # The same kind of lines with one lost, and with one invented.
        invoice(58.8, subtotal=100.0, tax_amount=8.0, discount_amount=10.0, total_amount=98.0),
        invoice(
            58.8, 39.2, 25.0, subtotal=100.0, tax_amount=8.0, discount_amount=10.0, total_amount=98.0
        ),
    ],
)
def test_a_lost_or_invented_line_is_not_hidden(data):
    found, result = rules("invoice", data)
    assert ("line_items", "LINE_SUM_MISMATCH") in found
    assert result.needs_review


def test_the_line_sum_message_repeats_no_value():
    _, result = rules("invoice", invoice(61.37, subtotal=100.0))
    message = next(e.message for e in result.errors if e.error_type == "LINE_SUM_MISMATCH")
    assert not any(c.isdigit() for c in message)


@pytest.mark.parametrize(
    ("doc_type", "data"),
    [
        ("invoice", {"invoice_number": "A-1", "total_amount": "20000"}),
        ("receipt", {"total": "20000", "items": [{"total": 5.0}]}),
    ],
)
def test_a_total_stored_as_a_string_is_reported_not_crashed_on(doc_type, data):
    found, result = rules(doc_type, data)
    assert {rule for _, rule in found} == {"NOT_A_NUMBER"}
    assert result.needs_review


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_line_total_that_is_no_finite_number_does_not_switch_the_sum_off(bad):
    data = {
        "invoice_number": "1",
        "subtotal": 100.0,
        "total_amount": 100.0,
        "line_items": [{"total": 100.0}, {"total": bad}],
    }
    result = validate("invoice", data, 0.95)
    assert result.needs_review
    assert [(e.field_path, e.error_type) for e in result.errors] == [("line_items", "NOT_A_NUMBER")]
