"""An invoice number that may come from another box goes to a person."""

import pytest

from app.services.validator import validate


def result(number, text):
    return validate("invoice", {"invoice_number": number, "total_amount": 50.0}, 0.95, text=text)


@pytest.mark.parametrize(
    ("number", "text"),
    [
        ("PX778", "INVOICE\nAcme Ltd\nPurchase Order # PX778\nTotal 50.00"),
        ("PX778", "INVOICE\nOrder No: PX778\nTotal 50.00"),
        ("PX778", "Job No: PX778\nAcme Ltd"),
        ("88-A", "| Customer Ref | 88-A |\n| Total | 50.00 |"),
        # Columns read one after the other: no invoice-number label in the block above.
        ("Q5551", "SALES INVOICE\nBuyer\nSeller\nRemarks\n\n/Q5551\n\nTerms\nNet 30"),
        # The header of the column says what it is.
        ("2002", "| Invoice # | Order # |\n| --- | --- |\n| 1001 | 2002 |"),
        ("1001", ":-\n1001\nAlt Order#\n"),
    ],
)
def test_number_beside_another_label_goes_to_review(number, text):
    checked = result(number, text)
    assert checked.needs_review
    assert [e.error_type for e in checked.errors] == ["INVOICE_NUMBER_LABEL"]


@pytest.mark.parametrize(
    ("number", "text"),
    [
        ("1001", "Order # 1001\nInvoice # 1001-2"),
        ("PX778", "Your invoice PX778\nInvoice Number: 4410"),
        ("PX778", "Invoice No PX778\nInvoice\n4410\nAgency"),
    ],
)
def test_another_labelled_invoice_number_goes_to_review(number, text):
    checked = result(number, text)
    assert checked.needs_review
    assert "INVOICE_NUMBER_CONFLICT" in [e.error_type for e in checked.errors]


def test_part_of_a_longer_number_goes_to_review():
    assert result("1001", "Invoice #\nInvoice Date\n05/10/20\n1001-2\n").needs_review


@pytest.mark.parametrize(
    ("number", "text"),
    [
        ("1001", "Invoice # 1001\nOrder # 77"),
        ("1001", "Order # 77 Invoice No.: 1001 Date 2024-01-02"),
        ("inv-7", "Invoice Number\nINV-7"),
        ("1001", "INVOICE 1001"),
        ("1001", "Invoice\n1001\nAgency\nAcme"),
        ("1001", "Tax Invoice No: 1001\nTotal 50.00"),
        ("1001", "Invoice #\nInvoice Date\nInvoice Month\nMay 2020\n05/10/20\n1001\n"),
        ("1001", "| Invoice # | 1001 | Order # | 77 |"),
        ("1001", "| Date | Invoice No | PO |\n| --- | --- | --- |\n| 2024-01-02 | 1001 | 77 |"),
        ("1001", "Date        Invoice No\n01/02/2024  1001"),
        ("1001", "INVOICE\n\nNo: 1001\nDate: 2024-01-02"),
        ("1001", "lnvoice No: 1001"),
        ("1001", "No de facture: 1001"),
        # One good place is enough, wherever else the number is printed.
        ("1001", "Reference 1001\nInvoice # 1001"),
        # A date or an amount after the label is not another invoice number.
        ("1001", "INVOICE 1001\nInvoice\n01/02/2024\nInvoice\n50.00"),
        # So is a page number under a label at the end of a page.
        ("1001", "INVOICE 1001\nInvoice #\n4\nTotal 50.00"),
        # The number names itself.
        ("INV-2024-7", "Acme Ltd\nINV-2024-7\nNet 30"),
        # Nothing to compare with.
        ("1001", "no number in the text"),
        ("1001", ""),
        (None, "Invoice # 1001"),
    ],
)
def test_number_beside_its_own_label_is_not_flagged(number, text):
    data = {"invoice_number": number, "document_number": "x", "total_amount": 50.0}
    checked = validate("invoice", data, 0.95, text=text)
    assert checked.errors == []
    assert not checked.needs_review


def test_only_invoices_are_checked_and_text_is_optional():
    data = {"invoice_number": "PX778", "receipt_number": "1", "po_number": "2"}
    assert validate("invoice", data, 0.95).errors == []
    assert validate("purchase_order", data, 0.95, text="Order # PX778").errors == []


def test_message_does_not_copy_the_document():
    """Messages are stored without redaction."""
    [error] = result("PX778", "John Smith account no PX778").errors
    assert "Smith" not in error.message
    assert "PX778" not in error.message


def test_long_text_is_checked_quickly():
    import time

    started = time.monotonic()
    result("1001", "Invoice # " * 100_000 + "\n" + "1001 " * 100_000 + "\n" * 100_000)
    assert time.monotonic() - started < 3
