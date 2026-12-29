"""The one-page demo is the comparison's real output, self-contained and honest."""

import base64
import json
import re
import shutil
from decimal import Decimal
from html.parser import HTMLParser

import pytest

from app.schemas.document_types import InvoiceSchema, PurchaseOrderSchema
from app.services.invoice_matcher import compare, to_csv
from scripts import render_invoice_po_demo as demo

SAMPLES = demo.EXAMPLES


def sample_result(folder=SAMPLES):
    documents = [
        json.loads((folder / name).read_text(encoding="utf-8"))
        for name in ("invoice.json", "purchase_order.json")
    ]
    return compare(
        InvoiceSchema.model_validate(documents[0]),
        PurchaseOrderSchema.model_validate(documents[1]),
    )


class _Text(HTMLParser):
    """The words a reader sees, with or without those inside tables."""

    def __init__(self, tables):
        super().__init__()
        self.skip = {"style", "title"} | (set() if tables else {"table"})
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        self.depth += tag in self.skip

    def handle_endtag(self, tag):
        self.depth -= tag in self.skip

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(data)


def visible(page, tables=True):
    parser = _Text(tables)
    parser.feed(page)
    return " ".join(" ".join(parser.parts).split())


@pytest.fixture
def samples(tmp_path, monkeypatch):
    """A copy of the samples that a test may change before rendering."""
    for name in ("invoice.json", "purchase_order.json", "cases.json"):
        shutil.copy(SAMPLES / name, tmp_path / name)
    monkeypatch.setattr(demo, "EXAMPLES", tmp_path)
    return tmp_path


def change(path, edit):
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_committed_page_matches_a_rebuild():
    assert demo.OUTPUT.read_bytes() == demo.render_page().encode("utf-8")


def test_extra_parts_add_up_to_the_extra_amount():
    result = sample_result()

    parts = demo.extra_parts(result)

    assert parts == (Decimal("50.00"), Decimal("21.00"), Decimal("45.00"))
    assert sum(parts) == result.extra_billed == Decimal("116.00")


def test_extra_parts_add_up_when_each_part_has_a_fraction_of_a_cent(samples):
    def invoice(data):
        data["line_items"] = [
            {"sku": "A", "description": "Bolt", "quantity": 1.5, "unit_price": 1.01},
        ]

    def order(data):
        data["line_items"] = [
            {"sku": "A", "description": "Bolt", "quantity": 0.5, "unit_price": 1.005},
        ]

    change(samples / "invoice.json", invoice)
    change(samples / "purchase_order.json", order)
    result = sample_result(samples)

    assert sum(demo.extra_parts(result)) == result.extra_billed


def test_page_shows_the_computed_amounts_and_count():
    text = visible(demo.render_page())

    assert "4 of 5 lines need a look" in text
    assert "Possibly billed above the order: $116.00" in text
    for amount in ("$50.00", "$21.00", "$45.00"):
        assert amount in text


def test_amounts_and_count_follow_the_documents(samples):
    def dearer_surcharge(data):
        data["line_items"][-1].update(unit_price=1045.0, total=1045.0)

    change(samples / "invoice.json", dearer_surcharge)

    text = visible(demo.render_page())

    assert "Possibly billed above the order: $1,116.00" in text
    assert "$1,045.00" in text


def test_download_link_holds_the_exact_spreadsheet():
    links = re.findall(r'href="data:text/csv;charset=utf-8;base64,([^"]+)"', demo.render_page())

    assert len(links) == 1
    assert base64.b64decode(links[0]) == b"\xef\xbb\xbf" + to_csv(sample_result()).encode("utf-8")


def test_markup_in_a_document_is_escaped(samples):
    def hostile(data):
        data["vendor_name"] = "<script>alert(1)</script>"
        data["line_items"][0]["description"] = '<img src=x onerror="alert(2)">'

    change(samples / "invoice.json", hostile)

    page = demo.render_page()

    assert "<script" not in page and "<img" not in page
    assert "&lt;script&gt;" in page and "&lt;img" in page


def test_page_is_self_contained():
    page = demo.render_page().lower()

    for outside in ("<script", "http://", "https://", "@import", "url(", "<link", "<img"):
        assert outside not in page


def test_page_claims_stay_inside_what_is_known():
    page = demo.render_page()
    text = visible(page).lower()

    assert "both documents are made up" in text
    assert "its accuracy has not been measured on real invoices or pdfs" in text
    assert "%" not in page
    for claim in ("accurate", "guarantee", "every mistake", "overbilled"):
        assert claim not in text
    for jargon in ("json", "schema", "sku", "extraction"):
        assert jargon not in text
    assert "\u2013" not in page and "\u2014" not in page


def test_pdf_sentence_follows_the_recorded_run(tmp_path, monkeypatch):
    report = json.loads(demo.PDF_REPORT.read_text(encoding="utf-8"))
    expected = f"read {report['correct']} of {report['of']} simple made-up"
    assert expected in visible(demo.render_page())

    worse = tmp_path / "report.json"
    worse.write_text(json.dumps({**report, "correct": 2}), encoding="utf-8")
    monkeypatch.setattr(demo, "PDF_REPORT", worse)

    assert "read 2 of 5 simple made-up" in visible(demo.render_page())


def test_page_length_outside_tables_fits_three_minutes():
    assert len(visible(demo.render_page(), tables=False).split()) <= 300
