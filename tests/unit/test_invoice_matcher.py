"""Invoice against purchase order comparison."""

import csv
import io
import itertools
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from app.schemas.document_types import InvoiceSchema, LineItem, PurchaseOrderSchema
from app.services.invoice_matcher import Status, compare, to_csv

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "examples" / "invoice_po"


def item(sku=None, desc=None, qty=1, price=10.0, total=None):
    if total is None and qty is not None and price is not None:
        total = round(qty * price, 2)
    return LineItem(sku=sku, description=desc, quantity=qty, unit_price=price, total=total)


def run(invoice_items, po_items, invoice=None, po=None, **kwargs):
    return compare(
        InvoiceSchema(line_items=invoice_items, **(invoice or {})),
        PurchaseOrderSchema(line_items=po_items, **(po or {})),
        **kwargs,
    )


def statuses(result):
    return [line.status for line in result.lines]


def test_identical_documents_need_no_review():
    result = run([item("A", "Bolt")], [item("A", "Bolt")])
    assert statuses(result) == [Status.MATCH]
    assert not result.needs_review


def test_price_and_quantity_differences_are_named():
    result = run(
        [item("A", qty=1, price=11), item("B", qty=2), item("C", qty=2, price=11)],
        [item("A", qty=1, price=10), item("B", qty=1), item("C", qty=1, price=10)],
    )
    assert statuses(result) == [Status.PRICE, Status.QUANTITY, Status.PRICE_AND_QUANTITY]
    assert result.needs_review


def test_one_cent_price_difference_is_marked_by_default():
    assert statuses(run([item("A", qty=9000, price=0.43)], [item("A", qty=9000, price=0.42)])) == [
        Status.PRICE
    ]


def test_price_tolerance_is_inclusive_and_opt_in():
    lines = ([item("A", price=10.01)], [item("A", price=10.0)])
    assert statuses(run(*lines, price_tolerance="0.01")) == [Status.MATCH]


def test_sku_matching_ignores_case_and_punctuation():
    assert statuses(run([item("ct 100")], [item("CT-100")])) == [Status.MATCH]


def test_different_skus_never_match_on_description():
    result = run([item("A1", "Brass zipper 7 in")], [item("A2", "Brass zipper 7 in")])
    assert statuses(result) == [Status.NOT_ON_PO, Status.NOT_ON_INVOICE]


def test_description_match_is_used_when_a_sku_is_missing():
    result = run([item(None, "Zipper, brass 7 in")], [item("Z7", "Brass zipper 7 in")])
    assert statuses(result) == [Status.MATCH]
    assert result.lines[0].matched_by == "description"


def test_descriptions_that_differ_only_in_a_number_do_not_match():
    result = run([item(None, "Brass zipper 9 in")], [item(None, "Brass zipper 7 in")])
    assert statuses(result) == [Status.NOT_ON_PO, Status.NOT_ON_INVOICE]


def test_ambiguous_description_is_sent_to_a_person():
    result = run(
        [item(None, "Brass zipper", price=10)],
        [item("Z1", "Brass zipper", price=10), item("Z2", "Brass zipper", price=12)],
    )
    assert result.lines[0].status is Status.CHECK
    assert "more than one" in result.lines[0].note


def test_split_lines_for_one_sku_are_added_together():
    result = run([item("A", qty=4), item("A", qty=6)], [item("A", qty=10)])
    assert statuses(result) == [Status.MATCH]


def test_split_lines_with_different_prices_are_not_hidden():
    result = run([item("A", qty=5, price=10), item("A", qty=5, price=12)], [item("A", qty=10)])
    assert result.needs_review
    assert Status.MATCH not in statuses(result)


@pytest.mark.parametrize("field", ["quantity", "unit_price"])
def test_unread_value_is_never_a_match(field):
    line = item("A")
    setattr(line, field, None)
    assert statuses(run([line], [item("A")])) == [Status.CHECK]


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_value_is_treated_as_unread(value):
    assert statuses(run([item("A", price=value, total=1)], [item("A")])) == [Status.CHECK]


def test_line_total_that_does_not_add_up_is_marked():
    result = run([item("A", qty=2, price=10, total=25)], [item("A", qty=2, price=10)])
    assert statuses(result) == [Status.CHECK]
    assert "25" in result.lines[0].note


def test_known_difference_keeps_its_status_when_the_line_total_is_also_wrong():
    result = run([item("A", qty=2, price=12, total=30)], [item("A", qty=2, price=10)])
    assert statuses(result) == [Status.PRICE]
    assert "30" in result.lines[0].note


def test_header_problems_are_reported():
    result = run(
        [item("A")],
        [item("A")],
        invoice={"vendor_name": "Other Co", "currency": "CAD", "subtotal": 99},
        po={"vendor_name": "Sample Co", "currency": "USD"},
    )
    text = " ".join(result.warnings).lower()
    assert "supplier" in text and "currency" in text and "subtotal" in text
    assert result.needs_review


def test_invoice_total_that_does_not_add_up_is_reported():
    result = run([item("A")], [item("A")], invoice={"subtotal": 10, "tax_amount": 1, "total_amount": 15})
    assert any("total" in w.lower() for w in result.warnings)


def test_total_check_accepts_tax_and_either_discount_sign():
    for discount in (2, -2):
        result = run(
            [item("A")],
            [item("A")],
            invoice={"subtotal": 10, "tax_amount": 1, "discount_amount": discount, "total_amount": 9},
        )
        assert not result.warnings


def test_empty_documents_are_not_reported_as_clean():
    assert run([], []).needs_review


def test_extra_cost_counts_only_lines_with_known_amounts():
    result = run(
        [item("A", qty=10, price=11), item("X", qty=1, price=45)],
        [item("A", qty=10, price=10)],
    )
    assert str(result.extra_billed) == "55.00"


def test_csv_neutralises_spreadsheet_formulas():
    result = run([item("=1+1", '=HYPERLINK("http://x")')], [])
    row = next(csv.DictReader(io.StringIO(to_csv(result))))
    assert row["invoice_description"].startswith("'=")
    assert row["sku"].startswith("'=")


def test_command_line_on_sample_documents(tmp_path):
    out = tmp_path / "result.csv"
    cmd = [sys.executable, str(ROOT / "scripts" / "compare_invoice_po.py")]
    cmd += [str(SAMPLES / "invoice.json"), str(SAMPLES / "purchase_order.json"), "--out", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert done.returncode == 1, done.stderr
    rows = list(csv.DictReader(out.open(newline="", encoding="utf-8-sig")))
    assert [r["result"] for r in rows] == [
        "price differs",
        "quantity differs",
        "match",
        "not on the order",
        "not on the invoice",
    ]
    assert "116.00" in done.stdout


def test_command_line_rejects_swapped_documents(tmp_path):
    cmd = [sys.executable, str(ROOT / "scripts" / "compare_invoice_po.py")]
    cmd += [str(SAMPLES / "purchase_order.json"), str(SAMPLES / "invoice.json")]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2
    assert "purchase order" in done.stderr


def test_samples_match_the_schemas():
    InvoiceSchema.model_validate(json.loads((SAMPLES / "invoice.json").read_text()))
    PurchaseOrderSchema.model_validate(json.loads((SAMPLES / "purchase_order.json").read_text()))


def _pdf(path, text):
    import fitz

    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text)
    doc.save(path)


def test_pdf_input_carries_extraction_doubts_into_the_result(tmp_path, monkeypatch):
    from app.services import claude_extractor
    from scripts import compare_invoice_po

    seen = []

    async def fake_extract(text, doc_type, *args, **kwargs):
        seen.append((doc_type, text.strip()))
        name = "invoice.json" if doc_type == "invoice" else "purchase_order.json"
        data = json.loads((SAMPLES / name).read_text())
        return claude_extractor.ExtractionResult(data=data, confidence=0.5)

    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    _pdf(tmp_path / "inv.pdf", "Invoice INV-7781 for Example Wholesale Co, cotton twill and zippers")
    _pdf(tmp_path / "po.pdf", "Purchase order PO-1042 for Sample Textile Supply, cotton twill")
    out = tmp_path / "out.csv"
    argv = ["compare", str(tmp_path / "inv.pdf"), str(tmp_path / "po.pdf"), "--out", str(out)]
    monkeypatch.setattr(sys, "argv", argv)

    assert compare_invoice_po.main() == 1
    assert [doc_type for doc_type, _ in seen] == ["invoice", "purchase_order"]
    assert "INV-7781" in seen[0][1] and "PO-1042" in seen[1][1]
    assert out.read_text(encoding="utf-8-sig").count("low confidence") == 2


def test_long_pdf_is_reported_as_possibly_incomplete(tmp_path, monkeypatch):
    from app.services import claude_extractor, ingestion
    from app.services.pdf_extractor import ExtractedContent
    from scripts import compare_invoice_po

    limit = claude_extractor.prompt_config.params.extract_text_limit

    async def fake_ingest(*args, **kwargs):
        return ExtractedContent(text="x" * (limit + 1))

    async def fake_extract(*args, **kwargs):
        return claude_extractor.ExtractionResult(data={}, confidence=1.0)

    monkeypatch.setattr(ingestion, "ingest", fake_ingest)
    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    path = tmp_path / "long.pdf"
    path.write_bytes(b"%PDF-1.4")
    _, warnings = compare_invoice_po.load(path, "invoice", InvoiceSchema)
    assert any("too long" in w for w in warnings)


@pytest.mark.parametrize("code", ["N/A", "none", "-", "TBD"])
def test_placeholder_codes_do_not_merge_different_items(code):
    result = run(
        [item(code, "Red hat", qty=5), item(code, "Blue scarf", qty=5)],
        [item(code, "Green sock", qty=10)],
    )
    assert statuses(result) == [Status.NOT_ON_PO, Status.NOT_ON_PO, Status.NOT_ON_INVOICE]


def test_codes_that_differ_only_in_punctuation_are_not_merged_silently():
    result = run([item("A-1-10", qty=5), item("A-11-0", qty=5)], [item("A-1-10", qty=10)])
    assert statuses(result) == [Status.CHECK]


def test_same_code_with_unrelated_descriptions_is_checked():
    assert statuses(run([item("A", "Red hat")], [item("A", "Copper pipe")])) == [Status.CHECK]


def test_total_is_checked_against_the_lines_when_there_is_no_subtotal():
    result = run([item("A")], [item("A")], invoice={"total_amount": 500})
    assert result.needs_review
    assert "500" in result.warnings[0]


def test_extra_cost_includes_a_charge_that_has_only_a_total():
    freight = LineItem(description="Freight", total=45)
    credit = LineItem(description="Goodwill credit", total=-30)
    result = run([item("A"), freight, credit], [item("A")])
    assert str(result.extra_billed) == "45.00"


def test_provider_error_is_not_reported_as_a_difference(tmp_path, monkeypatch, capsys):
    from app.services import claude_extractor
    from scripts import compare_invoice_po

    async def failing_extract(*args, **kwargs):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(claude_extractor, "extract", failing_extract)
    _pdf(tmp_path / "inv.pdf", "Invoice INV-7781 for Example Wholesale Co, cotton twill and zippers")
    argv = ["compare", str(tmp_path / "inv.pdf"), str(SAMPLES / "purchase_order.json")]
    monkeypatch.setattr(sys, "argv", argv)
    assert compare_invoice_po.main() == 2
    assert "provider unavailable" in capsys.readouterr().err


def test_unwritable_output_is_not_reported_as_a_difference(tmp_path, monkeypatch, capsys):
    from scripts import compare_invoice_po

    argv = ["compare", str(SAMPLES / "invoice.json"), str(SAMPLES / "purchase_order.json")]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(tmp_path / "missing" / "out.csv")])
    assert compare_invoice_po.main() == 2
    assert "could not write" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ("M8 bolt 10", "M10 bolt 8"),
        ("Pipe 6'", 'Pipe 6"'),
        ("Pipe 10 ft 6 in", "Pipe 6 ft 10 in"),
        ("Hats 10 black 5 white", "Hats 10 white 5 black"),
    ],
)
def test_different_sizes_with_the_same_words_are_never_a_match(invoiced, ordered):
    result = run([item(None, invoiced)], [item(None, ordered)])
    assert Status.MATCH not in statuses(result)
    assert result.needs_review


def test_different_sizes_on_one_invoice_are_not_added_together():
    result = run(
        [item(None, "M8 bolt 10", qty=5), item(None, "M10 bolt 8", qty=5)],
        [item(None, "M8 bolt 10", qty=10)],
    )
    assert Status.MATCH not in statuses(result)


@pytest.mark.parametrize("field", ["currency", "vendor_name"])
@pytest.mark.parametrize("side", ["invoice", "po"])
def test_value_read_on_only_one_document_is_reported(field, side):
    value = "CAD" if field == "currency" else "Sample Co"
    result = run([item("A")], [item("A")], **{side: {field: value}})
    assert result.needs_review
    assert "only" in result.warnings[0]


def test_pdf_pages_past_the_limit_are_reported(tmp_path, monkeypatch):
    from app.services import claude_extractor, ingestion
    from app.services.pdf_extractor import ExtractedContent
    from scripts import compare_invoice_po

    async def fake_ingest(*args, **kwargs):
        return ExtractedContent(text="short", metadata={"truncated": True})

    async def fake_extract(*args, **kwargs):
        return claude_extractor.ExtractionResult(data={}, confidence=1.0)

    monkeypatch.setattr(ingestion, "ingest", fake_ingest)
    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    path = tmp_path / "many.pdf"
    path.write_bytes(b"%PDF-1.4")
    _, warnings = compare_invoice_po.load(path, "invoice", InvoiceSchema)
    assert any("too long" in w for w in warnings)


def test_printed_csv_has_no_summary_mixed_in(monkeypatch, capsys):
    from scripts import compare_invoice_po

    argv = ["compare", str(SAMPLES / "invoice.json"), str(SAMPLES / "purchase_order.json")]
    monkeypatch.setattr(sys, "argv", argv)
    assert compare_invoice_po.main() == 1
    captured = capsys.readouterr()
    assert len(list(csv.DictReader(io.StringIO(captured.out)))) == 5
    assert "116.00" not in captured.out and "116.00" in captured.err


@pytest.mark.parametrize("prices", [(10, 12), (12, 10)])
def test_two_invoice_lines_that_fit_one_order_line_are_both_checked(prices):
    invoiced = [item(f"S{i}", "Brass zipper", price=p) for i, p in enumerate(prices)]
    result = run(invoiced, [item(None, "Brass zipper", price=10)])
    assert statuses(result) == [Status.CHECK, Status.CHECK, Status.NOT_ON_INVOICE]


@pytest.mark.parametrize("side", ["invoice", "order"])
def test_different_items_under_one_code_are_not_added_together_silently(side):
    split = [item("MISC", "Red hat", qty=5), item("MISC", "Copper pipe", qty=5)]
    whole = [item("MISC", "Red hat", qty=10)]
    result = run(split, whole) if side == "invoice" else run(whole, split)
    assert statuses(result) == [Status.CHECK]
    assert "Red hat" in result.lines[0].note and "Copper pipe" in result.lines[0].note


def test_reworded_description_on_a_split_line_is_still_the_same_item():
    result = run(
        [item("A", "Red hat", qty=5), item("A", "Hat, red", qty=5), item("A", qty=5)],
        [item("A", "Red hat", qty=15)],
    )
    assert statuses(result) == [Status.MATCH]


def unpriced(**values):
    return LineItem(sku="A", description="Bolt", **values)


@pytest.mark.parametrize("field", ["total_amount", "subtotal"])
def test_total_is_checked_when_the_lines_have_no_line_total(field):
    line = unpriced(quantity=1, unit_price=10)
    assert not run([line], [item("A", "Bolt")], invoice={field: 10}).needs_review
    result = run([line], [item("A", "Bolt")], invoice={field: 500})
    assert statuses(result) == [Status.MATCH]
    assert result.needs_review
    assert "500" in result.warnings[0]


def test_line_amounts_are_rounded_to_the_cent_before_they_are_added():
    lines = [unpriced(quantity=3, unit_price=0.335)]
    assert not run(lines, lines, invoice={"total_amount": 1.01}).warnings


@pytest.mark.parametrize("field", ["total_amount", "subtotal"])
def test_total_that_cannot_be_checked_is_reported(field):
    lines = [item("A", "Bolt"), LineItem(description="Freight")]
    result = run(lines, lines, invoice={field: 500})
    assert any("not checked" in w for w in result.warnings)


def test_unreadable_invoice_total_is_reported():
    result = run([item("A")], [item("A")], invoice={"total_amount": float("nan")})
    assert any("not checked" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ("Drill bit .5 mm", "Drill bit 5 mm"),
        ("Drill bit ,5 mm", "Drill bit 5 mm"),
        ("Plate 2 x.5", "Plate 2 x 5"),
        ("Washer (.25 in)", "Washer (25 in)"),
    ],
)
def test_leading_decimal_point_is_part_of_the_size(invoiced, ordered):
    assert Status.MATCH not in statuses(run([item(None, invoiced)], [item(None, ordered)]))


def test_decimal_with_and_without_a_leading_zero_is_the_same_size():
    result = run([item(None, "Drill bit .5 mm")], [item(None, "Drill bit 0.5 mm")])
    assert statuses(result) == [Status.MATCH]


def test_order_lines_that_an_undecided_invoice_line_could_be_are_checked_too():
    result = run(
        [item(None, "Brass zipper")],
        [item("Z1", "Brass zipper"), item("Z2", "Brass zipper"), item("H1", "Red hat")],
    )
    assert statuses(result) == [Status.CHECK, Status.CHECK, Status.CHECK, Status.NOT_ON_INVOICE]
    assert "invoice line" in result.lines[1].note


def test_order_line_that_two_invoice_lines_fit_says_so():
    result = run(
        [item("S1", "Brass zipper"), item("S2", "Brass zipper")], [item(None, "Brass zipper")]
    )
    assert "may be on the invoice" in result.lines[2].note


def test_summary_says_that_savings_are_not_netted_off(tmp_path, monkeypatch, capsys):
    from scripts import compare_invoice_po

    documents = {"invoice": (12, 8), "order": (10, 10)}
    for name, (quantity, price) in documents.items():
        line = {"sku": "A", "quantity": quantity, "unit_price": price}
        (tmp_path / f"{name}.json").write_text(json.dumps({"line_items": [line]}))
    argv = ["compare", str(tmp_path / "invoice.json"), str(tmp_path / "order.json")]
    monkeypatch.setattr(sys, "argv", argv)
    assert compare_invoice_po.main() == 1
    summary = capsys.readouterr().err
    assert "20.00" in summary
    assert "not subtracted" in summary


def test_unbilled_order_lines_under_one_code_name_every_item():
    result = run([], [item("MISC", "Red hat"), item("MISC", "Copper pipe")])
    assert statuses(result) == [Status.NOT_ON_INVOICE]
    assert "Copper pipe" in result.lines[0].note


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ("DRL-1.5", "DRL-15"),
        ("DRL-.5", "DRL-5"),
        ("A-1-10", "A-11-0"),
        ("P 100-200", "P100200"),
        ("R1/2", "R1.2"),
    ],
)
def test_codes_that_differ_inside_a_number_are_checked(invoiced, ordered):
    result = run([item(invoiced)], [item(ordered)])
    assert statuses(result) == [Status.CHECK]
    assert invoiced in result.lines[0].note and ordered in result.lines[0].note


@pytest.mark.parametrize(
    ("invoiced", "ordered"), [("ct_100 200", "CT-100-200"), ("A 1 B", "a-1-b"), ("7.5-X", "7.5X")]
)
def test_codes_written_with_other_separators_are_the_same(invoiced, ordered):
    assert statuses(run([item(invoiced)], [item(ordered)])) == [Status.MATCH]


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ("Drill bit 1.5 mm", "Drill bit 15 mm"),
        ("Drill bit .5 mm", "Drill bit 5 mm"),
        ("Drill bit 5 mm", "Drill bit 5 in"),
        ("Labels roll of 100", "Labels roll of 1000"),
        ("Red hat", "Red hat, box of 12"),
        ("Pipe 10 ft 6 in", "Steel pipe 6 ft 10 in"),
        ("Bolt 8 x 10", "Bolt 10 x 8"),
        ("Red hat", "Red scarf"),
    ],
)
def test_one_code_with_conflicting_descriptions_is_checked(invoiced, ordered):
    for first, second in ((invoiced, ordered), (ordered, invoiced)):
        result = run([item("MISC", first)], [item("MISC", second)])
        assert statuses(result) == [Status.CHECK]
        assert first in result.lines[0].note and second in result.lines[0].note


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ("Brass zipper 7in", "Metal zipper 7 in, brass"),
        ("Bolt 10 zinc", "Bolt, zinc, 10 mm"),
        ("Bolt 10 zinc", "Bolt 10 mm zinc"),
        ("Zinc bolt M8", None),
    ],
)
def test_one_code_with_more_detail_on_one_side_is_the_same_item(invoiced, ordered):
    for first, second in ((invoiced, ordered), (ordered, invoiced)):
        assert statuses(run([item("Z", first)], [item("Z", second)])) == [Status.MATCH]


@pytest.mark.parametrize("failure", ["returned as invalid", "raised"])
@pytest.mark.parametrize("bad", ["invoice", "purchase_order"])
def test_pdf_that_never_validates_is_an_error_not_a_difference(
    tmp_path, monkeypatch, capsys, bad, failure
):
    from instructor.core.exceptions import FailedAttempt, InstructorRetryException

    from app.services import claude_extractor
    from scripts import compare_invoice_po

    async def fake_extract(text, doc_type, *args, **kwargs):
        if doc_type != bad:
            data = json.loads((SAMPLES / f"{doc_type}.json").read_text())
            return claude_extractor.ExtractionResult(data=data, confidence=1.0)
        if failure == "raised":
            # Instructor puts every raw answer in its own message; the cause says what was wrong.
            reason = ValueError("no valid answer")
            attempt = FailedAttempt(attempt_number=1, exception=reason, completion="raw answer")
            raise InstructorRetryException(
                "raw answer", n_attempts=1, total_usage=0, failed_attempts=[attempt]
            ) from reason
        return claude_extractor.ExtractionResult(
            data={}, confidence=0.0, schema_valid=False, validation_errors=["no valid answer"]
        )

    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    for name in ("invoice", "purchase_order"):
        _pdf(tmp_path / f"{name}.pdf", f"Sample {name} for Example Wholesale Co, cotton twill")
    out = tmp_path / "out.csv"
    argv = ["compare", str(tmp_path / "invoice.pdf"), str(tmp_path / "purchase_order.pdf")]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(out)])

    assert compare_invoice_po.main() == 2
    error = capsys.readouterr().err
    assert f"{bad}.pdf: could not be read as the {bad.replace('_', ' ')}" in error
    assert "no valid answer" in error
    assert "raw answer" not in error
    assert not out.exists()


def test_same_line_amount_with_other_units_is_checked_by_hand():
    result = run(
        [item("CN-3", "Candle, box of 12", qty=120, price=3)],
        [item("CN-3", "Candle, box of 12", qty=10, price=36)],
    )

    assert statuses(result) == [Status.CHECK]
    assert str(result.extra_billed) == "0.00"
    assert "may count in different units" in result.lines[0].note


def test_same_line_amount_allows_for_a_rounded_piece_price():
    # 35.90 for a case of 12 is 2.9917 each, billed as 2.99.
    result = run(
        [item("CN-3", "Candle, box of 12", qty=120, price=2.99, total=358.8)],
        [item("CN-3", "Candle, box of 12", qty=10, price=35.9, total=359)],
    )

    assert statuses(result) == [Status.CHECK]
    assert str(result.extra_billed) == "0.00"


@pytest.mark.parametrize(
    "invoiced, ordered",
    [
        ({"qty": 12, "price": 11}, {"qty": 10, "price": 10}),
        ({"qty": 12, "price": 11, "total": 0}, {"qty": 10, "price": 10, "total": 0}),
    ],
    ids=["different amounts", "zero amounts"],
)
def test_same_line_amount_rule_leaves_real_differences_alone(invoiced, ordered):
    result = run([item("A", "Bolt", **invoiced)], [item("A", "Bolt", **ordered)])

    assert statuses(result) == [Status.PRICE_AND_QUANTITY]


def _document_rows(tmp_path, monkeypatch, **invoice_doubts):
    """Compare the sample PDFs with a faked extractor that doubts the invoice."""
    from app.services import claude_extractor
    from scripts import compare_invoice_po

    async def fake_extract(text, doc_type, *args, **kwargs):
        data = json.loads((SAMPLES / f"{doc_type}.json").read_text())
        doubts = invoice_doubts if doc_type == "invoice" else {}
        return claude_extractor.ExtractionResult(data=data, confidence=1.0, **doubts)

    monkeypatch.setattr(claude_extractor, "extract", fake_extract)
    for name in ("invoice", "purchase_order"):
        _pdf(tmp_path / f"{name}.pdf", f"Sample {name} for Example Wholesale Co, cotton twill")
    out = tmp_path / "out.csv"
    argv = ["compare", str(tmp_path / "invoice.pdf"), str(tmp_path / "purchase_order.pdf")]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(out)])

    assert compare_invoice_po.main() == 1
    rows = csv.DictReader(io.StringIO(out.read_text(encoding="utf-8-sig")))
    return [row["note"] for row in rows if row["result"] == "check the document"]


def test_review_note_reaches_the_result(tmp_path, monkeypatch):
    notes = ["correction was cut off, first answer kept", "a second note"]

    rows = _document_rows(tmp_path, monkeypatch, review_notes=notes)

    assert [f"invoice.pdf: {note}" for note in notes] == [r for r in rows if "invoice.pdf" in r]


def test_validation_error_reaches_the_result(tmp_path, monkeypatch):
    rows = _document_rows(tmp_path, monkeypatch, validation_errors=["removed unknown key 'x'"])

    assert "invoice.pdf: removed unknown key 'x'" in rows


def _one_line(ordered, billed):
    (order_qty, order_price), (inv_qty, inv_price) = ordered, billed
    return compare(
        InvoiceSchema(line_items=[LineItem(sku="A", quantity=inv_qty, unit_price=inv_price)]),
        PurchaseOrderSchema(line_items=[LineItem(sku="A", quantity=order_qty, unit_price=order_price)]),
    )


@pytest.mark.parametrize(
    ("ordered", "billed", "extra"),
    [
        ((10000, 0.02), (8000, 0.03), "80.00"),
        ((10000, 0.02), (11000, 0.0205), "25.50"),
        ((1000, 1.00), (990, 1.01), "9.90"),
        ((100, 1.00), (90, 2.00), "90.00"),  # a doubled price is not a pack of two
    ],
)
def test_real_overbilling_keeps_its_amount(ordered, billed, extra):
    result = _one_line(ordered, billed)
    assert result.lines[0].status is Status.PRICE_AND_QUANTITY
    assert result.extra_billed == Decimal(extra)


@pytest.mark.parametrize(
    ("ordered", "billed", "amounts"),
    [
        ((10, 36), (60, 3), ("180.00", "360.00")),  # half the cases, billed as pieces
        ((10, 36), (120, 3.10), ("372.00", "360.00")),  # pieces, at a higher price
        ((60, 3), (10, 36), None),  # twice the order, so not only a change of units
        ((120, 3), (5, 36), ("180.00", "360.00")),  # ordered in pieces, half billed in cases
        ((10, 35.90), (125, 2.99), ("373.75", "359.00")),
        ((10, 35.93), (120, 3), ("360.00", "359.30")),
    ],
)
def test_cases_against_pieces_are_checked_with_both_amounts_shown(ordered, billed, amounts):
    result = _one_line(ordered, billed)
    line = result.lines[0]
    if amounts is None:
        assert line.status is Status.PRICE_AND_QUANTITY
        return
    assert line.status is Status.CHECK
    assert "may count in different units" in line.note
    assert f"billed {amounts[0]}, ordered {amounts[1]}" in line.note
    assert result.needs_review


def test_extra_is_never_more_than_the_line_bills():
    # 65 pieces at 5.50 against 10 cases at 36: the price ratio is not a whole pack size.
    result = _one_line((10, 36), (65, 5.5))
    assert result.lines[0].status is Status.PRICE_AND_QUANTITY
    assert result.extra_billed == Decimal("357.50")


def test_negative_lines_are_not_read_as_other_units():
    result = _one_line((10, 36), (-120, 3))
    assert "different units" not in result.lines[0].note
    assert result.extra_billed == Decimal("0.00")


@pytest.mark.parametrize(
    ("ordered", "billed", "extra"),
    [
        # The order's printed total is wrong and too high, so it must not hide the difference.
        ({"qty": 10, "price": 36, "total": 3500}, {"qty": 120, "price": 30}, "3600.00"),
        ({"qty": 10, "price": 20, "total": 600}, {"qty": 9, "price": 60}, "360.00"),
        # The invoice's printed total is wrong and too low, so it must not hide it either.
        ({"qty": 10, "price": 20}, {"qty": 5, "price": 60, "total": 200}, "200.00"),
    ],
)
def test_a_wrong_printed_total_does_not_hide_overbilling(ordered, billed, extra):
    result = run([item("A", **billed)], [item("A", **ordered)])

    assert statuses(result) == [Status.PRICE_AND_QUANTITY]
    assert result.extra_billed == Decimal(extra)


@pytest.mark.parametrize(
    ("ordered", "billed", "amounts"),
    [
        (
            {"qty": 10, "price": 1.50, "total": 15},
            {"qty": 1000, "price": 0.02, "total": 15},
            "billed 15.00, ordered 15.00",
        ),
        (
            {"qty": 10, "price": 4.50, "total": 45},
            {"qty": 1000, "price": 0.05, "total": 45},
            "billed 45.00, ordered 45.00",
        ),
        (
            {"qty": 1000, "price": 0.01, "total": 14},
            {"qty": 10, "price": 1.40, "total": 14},
            "billed 14.00, ordered 14.00",
        ),
        (
            {"qty": 10, "price": 36, "total": 360},
            {"qty": 120, "price": 3.10, "total": 360},
            "billed 372.00 (quantity x price), ordered 360.00",
        ),
    ],
)
def test_printed_totals_are_used_when_only_the_unit_price_is_rounded(ordered, billed, amounts):
    result = run([item("A", **billed)], [item("A", **ordered)])

    assert statuses(result) == [Status.CHECK]
    assert amounts in result.lines[0].note
    assert result.extra_billed == Decimal("0.00")


def test_extra_is_capped_at_a_printed_total_with_a_rounded_price():
    # 1000 pieces printed at 0.02 for 15.00, where 10 were ordered at 1.00.
    result = run([item("A", qty=1000, price=0.02, total=15)], [item("A", qty=10, price=1)])

    assert statuses(result) == [Status.PRICE_AND_QUANTITY]
    assert result.extra_billed == Decimal("15.00")


HAT = {"sku": "MISC", "desc": "Red hat", "qty": 5}
PIPE = {"sku": "MISC", "desc": "Copper pipe", "qty": 5}


@pytest.mark.parametrize(
    ("invoiced", "ordered"),
    [
        ([HAT, PIPE], [HAT]),
        ([HAT], [HAT, PIPE]),
        # Each invoice line adds detail to the other, but only one of them fits the order.
        (
            [{**HAT, "desc": "Hat"}, {**HAT, "desc": "Hat, wool"}],
            [{**HAT, "desc": "Hat, cotton"}],
        ),
        # Codes 1.5 and 15 share a key, but may be different items.
        ([{**HAT, "sku": "A1.5"}, {**HAT, "sku": "A15"}], [{**HAT, "sku": "A1.5"}]),
    ],
    ids=["two items billed", "two items ordered", "one description fits", "codes differ"],
)
def test_one_code_for_two_items_is_checked_in_any_line_order(invoiced, ordered):
    for invoice_lines in (invoiced, invoiced[::-1]):
        for order_lines in (ordered, ordered[::-1]):
            result = run([item(**i) for i in invoice_lines], [item(**o) for o in order_lines])

            assert statuses(result) == [Status.CHECK]
            assert result.extra_billed == Decimal("0.00")


def test_more_detail_on_a_repeated_line_keeps_the_extra_amount():
    result = run([item(**HAT), item(**{**HAT, "desc": "Red hat, wool"})], [item(**HAT)])

    assert statuses(result) == [Status.QUANTITY]
    assert result.extra_billed == Decimal("50.00")


@pytest.mark.parametrize(
    ("invoiced", "ordered", "expected", "extra"),
    [
        (["M:Red hat", "M:Copper pipe"], [":Red hat"], [Status.CHECK], "0.00"),
        ([":Red hat"], ["M:Red hat", "M:Copper pipe"], [Status.CHECK], "0.00"),
        (["M:Hat", "M:Hat, wool"], [":Hat"], [Status.QUANTITY], "50.00"),
        ([":Hat"], ["M:Hat", "M:Hat, wool"], [Status.QUANTITY], "0.00"),
        # N/A and TBD are not codes, so these are one repeated item.
        (["N/A:Hat", "TBD:Hat"], ["n.a.:Hat"], [Status.QUANTITY], "50.00"),
        # Two lines fit the order about as well, so neither may take it by coming first.
        (
            [":red wool hat large", ":red wool hat"],
            [":red wool hat big"],
            [Status.CHECK, Status.CHECK, Status.NOT_ON_INVOICE],
            "0.00",
        ),
        # The line without a code fits both order lines, the other fits only the second.
        (
            [":Hat", "C9:Hat"],
            ["C1:Hat", ":Hat"],
            [Status.CHECK] * 4,
            "0.00",
        ),
    ],
    ids=[
        "no code on order",
        "no code on invoice",
        "extra detail, no code on order",
        "extra detail, no code on invoice",
        "placeholder codes",
        "two similar lines",
        "tie and rival",
    ],
)
def test_line_order_does_not_change_the_result(invoiced, ordered, expected, extra):
    def lines(texts):
        return [item(*text.split(":"), qty=5) for text in texts]

    for invoice_lines in itertools.permutations(invoiced):
        for order_lines in itertools.permutations(ordered):
            result = run(lines(invoice_lines), lines(order_lines))

            assert sorted(statuses(result)) == sorted(expected), (invoice_lines, order_lines)
            assert result.extra_billed == Decimal(extra)
