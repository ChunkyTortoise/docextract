"""Header values that the document text prints nowhere."""

import time
import tracemalloc

import pytest

from app.services.source_check import MAX_SEARCHED_CHARS, check_source


def problems(data, text):
    return {(p.field, p.rule) for p in check_source(data, text).problems}


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        (1080.0, "Total: $1,080.00"),
        (1080.0, "Summe 1.080,00 EUR"),
        (1080.0, "EUR1.080,00"),
        (25000.0, "TOTAL Rp25.000"),
        (1080.5, "Total 1 080,50"),
        (1080.0, "Total 1\u00a0080"),
        (1080.0, "CHF 1'080.00"),
        (-500.0, "Credit ($500.00)"),
        (100.0, "Total 1OO.OO"),  # a scan reads 0 as O
        ("1,080.00", "Total 1080.00"),
    ],
)
def test_amounts_as_documents_print_them(value, printed):
    assert not problems({"total_amount": value}, printed)


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        ("2024-03-15", "Date 2024-03-15"),
        ("2024-03-15", "Date 3/15/24"),
        ("2024-03-15", "Datum 15.03.2024"),
        ("2024-03-15", "Mar 15, 2024"),
        ("2024-03-15", "15 MARCH 2024"),
        ("2024-03-15", "15-Mar-24"),
        ("2024-03-15", "Mar 15 '24"),
        ("1985-03-15", "DOB 03/15/85"),
        ("2024-01-15T00:00:00", "Jan 15, 2024"),
        ("3/15/24", "March 15, 2024"),
        ("upon receipt", "Due Upon  Receipt"),
        ("2024-10-03", "Date 1O/O3/2024"),
    ],
)
def test_dates_as_documents_print_them(value, printed):
    assert not problems({"due_date": value}, printed)


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        ("INV-001", "Invoice inv-001."),
        ("INV 001", "No INV001"),
        ("INV001", "No INV 001"),
        ("INV-001", "No INV\u2013001"),
        ("A1005", "No A1OO5"),
        ("#1234", "Order#1234"),
        (12345, "Invoice #12345"),
    ],
)
def test_identifiers_ignore_case_spacing_and_dashes(value, printed):
    assert not problems({"invoice_number": value}, printed)


@pytest.mark.parametrize(
    ("data", "printed"),
    [
        ({"total_amount": 1080.0}, "Total 1,800.00"),
        ({"total_amount": 2100.0}, "Qty 2 100"),  # two columns are not one number
        ({"due_date": "2024-04-14"}, "Date 2024-03-15, Net 30"),  # worked out, not printed
        ({"due_date": "2024-03-15"}, "March 2024"),
        ({"invoice_number": "001"}, "Invoice INV2001"),  # part of a longer number
        ({"invoice_number": "1234"}, "12\n34"),
    ],
)
def test_a_value_the_text_does_not_print_is_a_problem(data, printed):
    assert problems(data, printed) == {(next(iter(data)), "NOT_IN_TEXT")}


def test_found_values_come_with_their_place():
    text = "Invoice INV-9\nDate 3/15/24\nTotal $1,080.00"
    data = {"invoice_number": "INV-9", "invoice_date": "2024-03-15", "total_amount": 1080.0}
    found = {f.field: text[f.start : f.end] for f in check_source(data, text).found}
    assert found == {
        "invoice_number": "INV-9",
        "invoice_date": "3/15/24",
        "total_amount": "1,080.00",
    }


def test_free_text_labels_empty_zero_and_lines_are_not_looked_up():
    data = {
        "vendor_name": "Nowhere Ltd",
        "notes": "made up",
        "payment_terms": "Net 90",
        "currency": "EUR",
        "tax_amount": 0,
        "discount_amount": 0.0,
        "tip_amount": "0.00",
        "subtotal": None,
        "invoice_number": "",
        "due_date": " ",
        "line_items": [{"total": 999.0}],
        "tables": [{"total": 5}],
    }
    result = check_source(data, "Invoice")
    assert not result.problems and not result.found


@pytest.mark.parametrize("text", ["", "  \n", None])
def test_without_text_nothing_passes(text):
    data = {"invoice_number": "A-1", "total_amount": 10.0, "due_date": "2024-01-01"}
    assert problems(data, text) == {(name, "NO_SOURCE_TEXT") for name in data}


@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("total_amount", "ten dollars"),
        ("total_amount", True),
        ("total_amount", [10.0]),
        ("total_amount", float("nan")),
        ("total_amount", float("inf")),
        ("due_date", 20240101),
        ("due_date", ["2024-01-01"]),
        ("invoice_number", {"no": 1}),
        ("invoice_number", float("nan")),
    ],
)
def test_a_value_of_the_wrong_kind_is_a_problem(name, bad):
    assert problems({name: bad}, "10 2024-01-01 1") == {(name, "UNREADABLE_VALUE")}


def test_messages_name_the_field_and_no_value():
    data = {"invoice_number": "SECRET-77", "total_amount": 4321.99, "due_date": "2031-07-09"}
    for problem in check_source(data, "nothing here").problems:
        assert problem.field in problem.message
        assert not any(c.isdigit() for c in problem.message)
        assert "SECRET" not in problem.message


@pytest.mark.parametrize("unit", ["123 ", "123\u00a0", "123'", "1 ", "1,", "1-"])
def test_long_runs_of_digit_groups_are_read_in_linear_time(unit):
    """The check runs inside the worker, so a slow pattern would hold up every job."""
    started = time.perf_counter()
    check_source({"total_amount": 5.5}, unit * 50_000)
    assert time.perf_counter() - started < 5


def test_one_very_long_word_at_the_end_of_the_searched_part_is_cut_off_quickly():
    text = "a" * (MAX_SEARCHED_CHARS - 2) + " 1250.00"
    started = time.perf_counter()
    assert problems({"total": 1.0}, text) == {("total", "NOT_IN_TEXT")}
    assert time.perf_counter() - started < 5


def test_an_amount_of_five_groups_is_still_found():
    assert problems({"total": 1234567890123.45}, "Total 1 234 567 890 123,45") == set()


@pytest.mark.parametrize("unit", ["1/1/24 ", "1 "])
def test_memory_does_not_grow_with_a_very_long_text(unit):
    text = unit * (3_000_000 // len(unit))
    tracemalloc.start()
    try:
        check_source({"total_amount": 5.5, "due_date": "2031-07-09"}, text)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 150_000_000


def test_a_value_printed_after_the_searched_part_is_a_problem_and_says_why():
    head = "Total 10.00\n"
    text = head + "word " * (MAX_SEARCHED_CHARS // 5) + "\nDue 2031-07-09"
    assert len(text) > MAX_SEARCHED_CHARS
    [problem] = check_source({"total_amount": 10.0, "due_date": "2031-07-09"}, text).problems
    assert (problem.field, problem.rule) == ("due_date", "NOT_IN_TEXT")
    assert f"first {MAX_SEARCHED_CHARS:,} characters" in problem.message


def test_a_number_split_by_the_end_of_the_searched_part_is_not_read_as_a_shorter_one():
    text = " " * (MAX_SEARCHED_CHARS - 3) + "1250.00"
    assert problems({"total": 125.0}, text) == {("total", "NO_SOURCE_TEXT")}
