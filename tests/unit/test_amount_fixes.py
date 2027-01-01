"""Two amount mistakes of the live runs, put right from what the document prints.

Rules that hold for every document:

1. A change needs proof in the text. Without it the data comes back as it was.
2. Money on a receipt is scaled all together or not at all, so sums keep adding up.
3. Every change leaves a note for a person, and the note holds no value from the document.
"""

from __future__ import annotations

import copy
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.amount_fixes import correct_amounts
from app.services.validator import validate
from tests.unit.test_extraction_failures_real_client import tool_answer, use_api  # noqa: F401

REPO = Path(__file__).resolve().parents[2]

# The layout of two recorded invoices: the amount stands above its label.
NET_TEXT = (
    "Payment Terms 30 Days\n\nAgency Commission\n$174.00\n\n$986.00\nNet Amount Due\n\n"
    "$0.00\nInvoice Balance as of 05/14/20\n\nGross Total\n$1,160.00\n\nWe warrant that"
)
SWAPPED = {"subtotal": 986.0, "tax_amount": None, "discount_amount": 174.0, "total_amount": 1160.0}

RUPIAH_TEXT = (
    "THAI ICED TEA\n1 @20,000 20.000\nSUB-TOTAL 40.000\nGRAND TOTAL 40.000\n"
    "CASH 100.000\nCHANGED 60.000"
)
SMALL = {
    "items": [{"description": "Tea", "quantity": 2.0, "unit_price": 20.0, "total": 40.0}],
    "subtotal": 40.0,
    "tax_amount": None,
    "tip_amount": 0.0,
    "total": 40.0,
    "currency": None,
}


def unchanged(doc_type, data, text):
    before = copy.deepcopy(data)
    return correct_amounts(doc_type, data, text) == (before, []) and data == before


# --- Invoices: net and gross in each other's place ---


def test_net_amount_due_becomes_the_total():
    fixed, [note] = correct_amounts("invoice", SWAPPED, NET_TEXT)
    assert fixed == SWAPPED | {"subtotal": 1160.0, "total_amount": 986.0}
    assert "net amount due" in note
    assert not re.search(r"\d", note)
    assert SWAPPED["total_amount"] == 1160.0  # the caller's data is not touched


def test_the_total_rule_fails_before_and_passes_after():
    def total_errors(data):
        return [e for e in validate("invoice", data).errors if e.field_path == "total_amount"]

    assert total_errors(SWAPPED)
    assert not total_errors(correct_amounts("invoice", SWAPPED, NET_TEXT)[0])


@pytest.mark.parametrize(
    "line",
    [
        "Net Amount Due: $986.00",
        "NET AMOUNT DUE USD 986.00",
        "| Net Amount Due | $986.00 |",
        "Net  Amount Payable\n986.00",
        "Net Amt Due\u00a0$986.00",
    ],
)
def test_ways_to_print_the_net_amount_due(line):
    text = f"Gross Total $1,160.00\nCommission $174.00\n{line}"
    assert correct_amounts("invoice", SWAPPED, text)[0]["total_amount"] == 986.0


@pytest.mark.parametrize("line", ["Sales Tax $0.00", "Tax ID 12-3456789", "Send a copy of form W-9"])
def test_lines_without_a_tax_amount_do_not_stop_the_exchange(line):
    assert correct_amounts("invoice", SWAPPED, f"{NET_TEXT}\n{line}")[0]["total_amount"] == 986.0


@pytest.mark.parametrize(
    "change",
    [
        {"subtotal": 1160.0, "total_amount": 986.0},  # right already
        {"total_amount": 1160.01},  # one cent off is another sum
        {"discount_amount": None},
        {"discount_amount": 0.0, "total_amount": 986.0},
        {"discount_amount": -174.0},
        {"tax_amount": 5.0},  # the total can hold the tax
        {"subtotal": None},
        {"total_amount": None},
        {"subtotal": "986.00"},
        {"total_amount": float("nan")},
        {"discount_amount": True},
    ],
)
def test_invoice_amounts_that_do_not_show_the_swap_stay(change):
    data = SWAPPED | change
    fixed, notes = correct_amounts("invoice", data, NET_TEXT)
    assert repr(fixed) == repr(data)
    assert notes == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "Gross Total $1,160.00\nCommission $174.00\nNet $986.00",  # no such label
        "Net Amount Due\n$1,160.00\nSubtotal $986.00",  # the label is on the stored total
        "$986.00\nNet Amount Due\n$1,160.00",  # which of the two?
        "$1,986.00\nNet Amount Due",  # the end of another number
        "$986.005\nNet Amount Due",
        NET_TEXT + "\n$38.49\n\n$1,024.49\nAmount Due",  # tax comes on top
        NET_TEXT + "\nTotal Due $1,160.00",
        NET_TEXT + "\nBalance payable $1,160.00",
        NET_TEXT + "\nSales Tax $38.49",
        NET_TEXT + "\nVAT 20% $197.20",
        # Payment terms, not labels of an amount
        "Discount $174.00\nSubtotal $986.00\nNet Due in 30 days\nTotal $1,160.00",
        "Discount $174.00\nSubtotal $986.00\nNet Amount Due within 30 days\nTotal $1,160.00",
        "Discount $174.00\nSubtotal $986.00\nNet Amount Due 30 days\nTotal $1,160.00",
        # The difference is a charge, and the model stored it as a discount
        "$986.00\nNet Amount Due\nFreight $174.00\nTotal $1,160.00",
        "$986.00\nNet Amount Due\nVAT $174.00\nTotal $1,160.00",
        "Discount $10.00\nFreight $174.00\n$986.00\nNet Amount Due\nTotal $1,160.00",
    ],
)
def test_invoice_text_that_does_not_prove_the_swap_changes_nothing(text):
    assert unchanged("invoice", SWAPPED, text)


@pytest.mark.parametrize(
    "line",
    [
        "Early payment discount applied",
        "Prompt-payment discount",
        "Cash discount",
        "Net Amount Due $986.00 if paid by 01/10",
        "Commission is lost unless paid within 30 days",
        "Discount valid when payment is received before 01/10",
        "Terms 2% 10, net 30",
        "Terms 2/10 net 30",
    ],
)
def test_a_discount_that_depends_on_the_payment_date_proves_nothing(line):
    assert unchanged("invoice", SWAPPED, f"{NET_TEXT}\n{line}")


@pytest.mark.parametrize(
    "term",
    [": 30 days", " - 30 days", " (in 30 days)", ": within 30 days", " date 02/02", " before 02/02"],
)
def test_a_payment_term_is_not_the_label_of_an_amount(term):
    text = f"Subtotal $986.00\nNet Amount Due{term}\nDiscount $174.00\nTotal $1,160.00"
    assert unchanged("invoice", SWAPPED, text)


@pytest.mark.parametrize(
    "line",
    ["Taxes $38.49", "T.V.A. 20% 38.49", "TVA 38.49", "IVA 21% 38.49", "MwSt. 19% 38.49",
     "PST $38.49", "QST $38.49", "V.A.T. $38.49"],
)
def test_other_words_for_tax_stop_the_exchange(line):
    assert unchanged("invoice", SWAPPED, f"{NET_TEXT}\n{line}")


@pytest.mark.parametrize(
    "line",
    ["", ": Net 30", " 02/02/2020", " no later than 30 days", ": thirty days", " at signing"],
)
def test_an_amount_with_its_own_label_is_not_the_net_amount_due(line):
    text = f"Discount $174.00\nTotal $1,160.00\nSubtotal $986.00\nNet Amount Due{line}"
    assert unchanged("invoice", SWAPPED, text)


def test_an_amount_above_the_label_needs_the_label_alone_on_its_line():
    text = "Discount $174.00\nTotal $1,160.00\n$986.00\nNet amount due every month"
    assert unchanged("invoice", SWAPPED, text)


@pytest.mark.parametrize(
    "lines",
    ["$986.00\r\nNet Amount Due\r\n", "| $986.00 |\n| Net Amount Due |", "USD 986.00\n\n NET AMOUNT DUE:"],
)
def test_ways_to_print_the_amount_above_its_label(lines):
    text = f"Gross Total $1,160.00\nCommission $174.00\n{lines}"
    assert correct_amounts("invoice", SWAPPED, text)[0]["total_amount"] == 986.0


@pytest.mark.parametrize(
    "line",
    ["Tax Amount $38.49", "Tax Total: 38.49", "Sales Tax Due\n$38.49", "Umsatzsteuer 19% 38,49"],
)
def test_tax_with_a_word_before_its_amount_stops_the_exchange(line):
    assert unchanged("invoice", SWAPPED, f"{NET_TEXT}\n{line}")


@pytest.mark.parametrize(
    "line", ["Discount if you pay by 01/10", "Pay by January 10 to take it", "Pay within 10 days"]
)
def test_a_discount_for_those_who_pay_in_time_proves_nothing(line):
    assert unchanged("invoice", SWAPPED, f"{NET_TEXT}\n{line}")


def test_how_to_pay_does_not_stop_the_exchange():
    assert correct_amounts("invoice", SWAPPED, f"{NET_TEXT}\nPay by check")[1]


@pytest.mark.parametrize("label", ["Subtotal", "SUB-TOTAL:", "Sub Total (USD)"])
@pytest.mark.parametrize("below", ["Jan 30, 2020\nTotal\n$1,160.00", "Total\n$1,160.00"])
def test_a_subtotal_named_one_line_up_is_not_the_net_amount_due(label, below):
    text = f"Discount $174.00\n{label}\n$986.00\nNet Amount Due\n{below}"
    assert unchanged("invoice", SWAPPED, text)


@pytest.mark.parametrize("line", ["Tax: USD 38.49", "Tax (USD) 38.49", "VAT 20% EUR 38.49"])
def test_tax_with_a_currency_code_stops_the_exchange(line):
    assert unchanged("invoice", SWAPPED, f"{NET_TEXT}\n{line}")


# --- Receipts: 40.000 read as 40 ---


def test_dot_groups_are_thousands_when_an_amount_is_also_printed_with_a_comma():
    fixed, [note] = correct_amounts("receipt", SMALL, RUPIAH_TEXT)
    assert fixed == SMALL | {
        "items": [{"description": "Tea", "quantity": 2.0, "unit_price": 20000.0, "total": 40000.0}],
        "subtotal": 40000.0,
        "total": 40000.0,
    }
    assert "thousands" in note
    assert "40" not in note
    assert SMALL["items"][0]["total"] == 40.0  # the caller's data is not touched


@pytest.mark.parametrize("mark", ["Rp", "Rp. ", "RP ", "IDR "])
def test_dot_groups_are_thousands_in_rupiah(mark):
    data = {"items": [], "total": 25.5}
    assert correct_amounts("receipt", data, f"TOTAL {mark}25.500")[0]["total"] == 25500.0


@pytest.mark.parametrize(
    "change",
    [
        {"total": 40000.0},  # a total that is right already
        {"total": None},
        {"total": "40.0"},
        {"total": float("inf")},
        {"subtotal": 39.0},  # one amount that is not printed
        {"items": [{"description": "Tea", "quantity": 2.0, "unit_price": 20.0, "total": 40000.0}]},
        {"items": ["Tea"]},
        {"items": "Tea"},
    ],
)
def test_receipt_is_scaled_all_together_or_not_at_all(change):
    assert unchanged("receipt", SMALL | change, RUPIAH_TEXT)


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        "Tea 20.000\nTOTAL 40.000",  # three decimals or thousands: nothing says which
        "Tea Rp 20.000\nTOTAL 40.00",  # the total has cents
        "Tea Rp 20.000\nTOTAL 40.000\nCARD 40.00",
        "Tea Rp 20.000\nTOTAL 1.40.000",
        "Tea KD 20.000\nTOTAL KD 40.000\nPoints 20,000",  # Kuwaiti dinars have three decimals
    ],
)
def test_receipt_text_that_does_not_prove_thousands_changes_nothing(text):
    assert unchanged("receipt", SMALL, text)


@pytest.mark.parametrize("currency", ["KWD", "BHD", "OMR", "USD"])
def test_receipt_in_another_currency_than_rupiah_stays(currency):
    assert unchanged("receipt", SMALL | {"currency": currency}, RUPIAH_TEXT)


def test_receipt_the_model_read_as_rupiah_is_corrected():
    assert correct_amounts("receipt", SMALL | {"currency": "IDR"}, RUPIAH_TEXT)[1]


@pytest.mark.parametrize("mark", ["K.D.", "kd", "B.D.", "R.O.", "J.D.", "د.ك", "ر.ع."])
def test_other_ways_to_print_a_currency_with_three_decimals(mark):
    text = f"Cashier: RP\nTea {mark} 20.000\nTOTAL {mark} 40.000\nPoints 20,000"
    assert unchanged("receipt", SMALL, text)


@pytest.mark.parametrize("total", ["500", "Rp 500", "Rp500", "500.", "500.00", "500,-"])
def test_a_total_printed_as_it_was_read_stays(total):
    data = {"items": [{"quantity": 1.0, "unit_price": 500.0, "total": 500.0}], "total": 500.0}
    text = f"Candy Rp {total}\nTOTAL {total}\nCASH Rp 500.000\nCHANGE Rp 499.500"
    assert unchanged("receipt", data, text)


def test_three_decimals_of_a_fuel_price_stay():
    text = "REGULAR\n14.220 GAL @ 3.799\nFUEL TOTAL $54.02\nPoints 3,799"
    items = [{"description": "Regular", "quantity": 14.22, "unit_price": 3.799, "total": 54.02}]
    assert unchanged("receipt", {"items": items, "total": 54.02}, text)


def test_corrected_data_is_not_changed_again():
    for doc_type, data, text in (
        ("invoice", SWAPPED, NET_TEXT),
        ("receipt", SMALL, RUPIAH_TEXT),
    ):
        assert unchanged(doc_type, correct_amounts(doc_type, data, text)[0], text)


@pytest.mark.parametrize("doc_type", ["purchase_order", "bank_statement", "unknown"])
def test_other_document_types_stay(doc_type):
    assert unchanged(doc_type, SWAPPED, NET_TEXT)
    assert unchanged(doc_type, SMALL, RUPIAH_TEXT)


def test_a_long_text_is_searched_quickly():
    for text in ("1" * 200_000, "1." * 100_000, "1 " * 100_000, "net amount due " * 15_000, "if paid " * 25_000, "\n" * 200_000, "1\n" * 100_000):
        assert unchanged("invoice", SWAPPED, text)
        assert unchanged("receipt", SMALL, text)


# --- The 60 recorded documents ---


def _recorded(run, key):
    folder = REPO / "docs/evidence" / run
    answers = json.loads((REPO / "evals" / key / "answer_key.json").read_text())["documents"]
    for row in json.loads((folder / "run.json").read_text())["two_pass"]:
        call = next((c for c in row["calls"] if c["operation"] == "extract"), None)
        if call is None:
            continue  # no schema for its type, so nothing was extracted
        content = json.loads((folder / call["file"]).read_text())["request_body"]["messages"][0][
            "content"
        ]
        if not isinstance(content, str):
            content = "".join(part.get("text", "") for part in content)
        text = re.search(r"<untrusted_document>\n(.*)\n</untrusted_document>", content, re.DOTALL)
        yield row["id"], row["document_type"], row["extracted_data"], text[1], answers[row["id"]]


def test_recorded_documents_change_only_where_the_answer_was_wrong():
    """Development data: these documents were read while the rules were written."""
    changed = {}
    seen = 0
    for run, key in (
        ("2026-12-29-held-out", "held_out_live"),
        ("2026-12-31-held-out-second", "held_out_second"),
    ):
        for name, doc_type, data, text, answer in _recorded(run, key):
            seen += 1
            fixed, notes = correct_amounts(doc_type, data, text)
            if not notes:
                assert fixed == data
                continue
            total = "total_amount" if doc_type == "invoice" else "total"
            changed[name.rsplit("-", 4)[0] if doc_type == "invoice" else name] = fixed[total]
            assert Decimal(str(fixed[total])) == Decimal(answer["fields"][total])
    assert seen > 40
    assert changed == {
        "vrdu-c0aae421": 17935.0,
        "vrdu-d112d83b": 986.0,
        "cord-v2-test-052": 40000.0,
        "cord-v2-test-092": 240000.0,
    }


# --- Inside the extractor ---


@pytest.mark.parametrize(
    ("doc_type", "data", "text", "field", "value"),
    [
        ("invoice", SWAPPED, NET_TEXT, "total_amount", 986.0),
        ("receipt", SMALL, RUPIAH_TEXT, "total", 40000.0),
    ],
)
@pytest.mark.parametrize("confidence", [0.95, 0.1])
async def test_extract_corrects_the_amounts_after_the_last_pass(
    use_api, doc_type, data, text, field, value, confidence  # noqa: F811
):
    from app.services import claude_extractor

    def answer(payload):
        if payload["tools"][0]["name"] == "apply_corrections":
            return tool_answer(payload, {"corrections": {field: data[field]}})
        return tool_answer(payload, data | {"extraction_confidence": confidence})

    use_api(answer)
    result = await claude_extractor.extract(text, doc_type)
    assert result.data[field] == value
    assert result.schema_valid is True
    assert len(result.amount_notes) == 1
    assert result.amount_notes[0] in result.review_notes
    assert json.loads(result.raw_response)[field] == data[field]  # what the model said is kept
