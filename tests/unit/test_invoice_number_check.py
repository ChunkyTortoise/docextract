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
        ("PX778", "Facture N°\nCommande N° PX778"),
        # The model can return the no-break space that the page prints.
        ("PX\u00a0778", "Order No: PX 778"),
        ("77", "Invoice notes: 77"),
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
        ("PX778", "Your invoice PX778\nFacture N° 4410"),
        ("PX778", "Your invoice PX778\nInv: 4410"),
        ("PX778", "Your invoice PX778\nInvoiceNo: 4410"),
        ("1NV-1001", "Your invoice 1NV-1001\nInvoice No: 1NV-1002"),
        ("PX778", "Your invoice PX778\n1nvoice-No: 4410"),
        ("CM-41", "Invoice No: 1001\nCredit Memo # CM-41"),
        ("PX778", "Your invoice PX778\nInvoice\u00a0No 4410"),
        # Only the whole number counts as the same one.
        ("2024 001", "Your invoice 2024 001\nInvoice No: 2024 002"),
        ("2024 001", "Your invoice 2024 001\nInvoice No: 2024"),
        ("1001", "Your invoice 1001\nInvoice No: 10015"),
        # These look like a date or an amount, and are not.
        ("PX778", "Your invoice PX778\nInvoice #\n2024-MAR-001"),
        ("PX778", "Your invoice PX778\nInvoice #\nDEC1001"),
        ("PX778", "Your invoice PX778\nInvoice #\n1001,1002"),
    ],
)
def test_another_labelled_invoice_number_goes_to_review(number, text):
    checked = result(number, text)
    assert checked.needs_review
    assert "INVOICE_NUMBER_CONFLICT" in [e.error_type for e in checked.errors]


@pytest.mark.parametrize("text", ["1nvoice No: 1001 Order # 77", "InvoiceNo: 1001 Terms 77"])
def test_a_label_belongs_to_the_value_right_after_it(text):
    rules = [e.error_type for e in result("77", text).errors]
    assert "INVOICE_NUMBER_CONFLICT" in rules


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
        # Other ways to write the label.
        ("1001", "Facture N° 1001"),
        ("1001", "Factura Nº 1001"),
        ("1001", "FACTURE\nN° 1001"),
        ("1001", "Invoice Nbr: 1001"),
        ("1001", "Inv: 1001"),
        ("1001", "Invoice\u00a0No:\u00a01001"),
        ("1001", "Invoice\u00a0Number\n1001"),
        ("1001", "Invoice     No: 1001"),
        ("1001", "InvoiceNo: 1001"),
        ("1001", "InvoiceNumber 1001"),
        ("1001", "Invoice-No: 1001"),
        ("1001", "Invoice_No: 1001"),
        ("1001", "Invoice / No: 1001"),
        # OCR reads the capital I as 1, on the line of the number and after another value.
        ("1001", "1nvoice No: 1001"),
        ("1001", "1nvoice 1001"),
        ("1001", "Acme Ltd\n1nvoice No\n1001"),
        ("1001", "Order # 77 1nvoice No: 1001"),
        # The number itself can start with a misread I, in the text, in the answer, or in both.
        ("1NV-1001", "Invoice No: 1NV-1001"),
        ("1nv 1001", "Invoice No: 1nv 1001"),
        ("INV-1001", "Invoice No: 1NV-1001"),
        ("1NV-1001", "Invoice No: INV-1001"),
        ("1NV-1001", "Acme Ltd\n1NV-1001\nNet 30"),
        # The number of a credit memo is what the invoice number field holds for one.
        ("CM-41", "CREDIT MEMO  #CM-41\nDate: 2026-03-01"),
        ("CM-41", "Credit Note No: CM-41"),
        ("CM-41", "Credit Memo Number\nCM-41"),
        ("CM-41", "| Date | Credit Memo No |\n| --- | --- |\n| 2024-01-02 | CM-41 |"),
        # On an invoice, a credit memo that was set off is not another invoice number.
        ("1001", "Invoice No: 1001\nCredit Memo # CM-41"),
        # A number printed with a space is not another number.
        ("2024 001", "Invoice No: 2024 001"),
        ("2024 001", "Invoice No: 2024\u00a0001"),
        ("2024001", "Invoice No: 2024 001"),
        # An amount or a date under the label is not another number.
        ("1001", "INVOICE 1001\nInvoice #\n1,250.00"),
        ("1001", "INVOICE 1001\nInvoice #\n1.250,00€"),
        ("1001", "INVOICE 1001\nInvoice #\n27,500"),
        ("1001", "INVOICE 1001\nInvoice #\n02-Jan-2024"),
        ("1001", "INVOICE 1001\nInvoice #\nJan-02-2024"),
        # Nor is what stands under the title of the page.
        ("1001", "INVOICE\nPO-778\nInvoice No: 1001"),
        ("1001", "INVOICE\n555-1234\nInvoice No: 1001"),
        # The number names itself.
        ("INV-2024-7", "Acme Ltd\nINV-2024-7\nNet 30"),
        # Nothing to compare with.
        ("1001", "no number in the text"),
        ("1001", ""),
    ],
)
def test_number_beside_its_own_label_is_not_flagged(number, text):
    data = {"invoice_number": number, "document_number": "x", "total_amount": 50.0}
    checked = validate("invoice", data, 0.95, text=text)
    assert checked.errors == []
    assert not checked.needs_review


def test_a_missing_number_is_reported_as_missing_and_not_by_the_label_check():
    checked = result(None, "Invoice # 1001")
    assert [e.error_type for e in checked.errors] == ["MISSING_REQUIRED"]


def test_only_invoices_are_checked_and_text_is_optional():
    data = {
        "invoice_number": "PX778",
        "receipt_number": "1",
        "po_number": "2",
        "total_amount": 50.0,
    }
    assert validate("invoice", data, 0.95).errors == []
    assert validate("purchase_order", data, 0.95, text="Order # PX778").errors == []


def test_message_does_not_copy_the_document():
    """Messages are stored without redaction."""
    [error] = result("PX778", "John Smith account no PX778").errors
    assert "Smith" not in error.message
    assert "PX778" not in error.message


def test_long_text_is_checked_quickly():
    import time

    # Without the limit on the text read after a label, this size takes over 8 seconds.
    started = time.monotonic()
    result("1001", "Invoice # " * 20_000 + "\n" + "1001 " * 20_000 + "\n" * 20_000)
    assert time.monotonic() - started < 3
