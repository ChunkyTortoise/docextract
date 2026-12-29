#!/usr/bin/env python3
"""Write the one-page invoice check demo from the real comparison of the made-up samples.

    python scripts/render_invoice_po_demo.py

Every result, count and amount on the page comes from compare(). No model call, no network.
"""

from __future__ import annotations

import base64
import json
import sys
from datetime import datetime
from decimal import Decimal
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas.document_types import (  # noqa: E402
    InvoiceSchema,
    LineItem,
    PurchaseOrderSchema,
)
from app.services.invoice_matcher import (  # noqa: E402
    ComparisonResult,
    LineComparison,
    Status,
    compare,
    to_csv,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "invoice_po"
OUTPUT = EXAMPLES / "demo.html"
PDF_CHECK = EXAMPLES.parents[1] / "docs" / "evidence" / "invoice-po-pdf-check"
PDF_REPORT = PDF_CHECK / "full" / "report.json"

CENT = Decimal("0.01")
LABELS = {
    Status.MATCH: "Matches",
    Status.PRICE: "Price differs",
    Status.QUANTITY: "Quantity differs",
    Status.PRICE_AND_QUANTITY: "Price and quantity differ",
    Status.NOT_ON_PO: "Not on the order",
    Status.NOT_ON_INVOICE: "Not on the invoice",
    Status.CHECK: "Check by hand",
}

# Ink, rule and highlight colors are the values in frontend/theme.py and .streamlit/config.toml.
STYLE = """
:root { --ink: #17203A; --muted: #535E73; --rule: #C3CBD3; --paper: #FFFFFF;
  --desk: #E6EAED; --mark: #FFE45C; }
* { box-sizing: border-box; }
body { margin: 0; padding: 16px 10px; background: var(--desk); color: var(--ink);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  overflow-wrap: break-word; }
main { max-width: 1000px; margin: 0 auto; padding: 28px 18px; background: var(--paper);
  border: 1px solid var(--rule); }
h1 { font-size: 28px; line-height: 1.15; margin: 0 0 8px; }
h2 { font-size: 20px; line-height: 1.3; margin: 32px 0 10px; }
h3 { font-size: 16px; margin: 0 0 6px; }
p { margin: 0 0 10px; }
.documents { display: grid; grid-template-columns: minmax(0, 1fr); gap: 24px; margin-top: 24px; }
.documents section { display: grid; grid-template-columns: minmax(0, 1fr); align-content: start; }
table { justify-self: stretch; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; vertical-align: top; padding: 7px 5px;
  border-bottom: 1px solid var(--rule); }
th { color: var(--muted); font-weight: 600; }
.number { text-align: right; white-space: nowrap; }
.differs { background: var(--mark); }
.tag { display: block; font-weight: 700; }
.code { display: block; color: var(--muted); font-size: 12px; }
.differs .code { color: var(--ink); }
.total { font-size: 22px; font-weight: 700; }
.button { display: inline-block; padding: 10px 16px; border: 2px solid var(--ink);
  color: var(--ink); font-weight: 700; text-decoration: none; }
@media (min-width: 700px) {
  body { padding: 32px; }
  main { padding: 48px; }
  .documents { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
}
"""


def extra_parts(result: ComparisonResult) -> tuple[Decimal, Decimal, Decimal]:
    """Higher price, extra quantity, charges not on the order. They add up to extra_billed."""
    price = quantity = Decimal(0)
    for line in result.lines:
        inv, po = line.invoice, line.order
        if line.status in (Status.CHECK, Status.MATCH) or inv is None or po is None:
            continue
        if None in (inv.quantity, inv.unit_price, po.quantity, po.unit_price):
            continue
        price += max((inv.unit_price - po.unit_price) * inv.quantity, Decimal(0))
        quantity += max((inv.quantity - po.quantity) * po.unit_price, Decimal(0))
    # Round the running sums, not each part, so the three always add up to the total.
    higher_price = price.quantize(CENT)
    extra_quantity = (price + quantity).quantize(CENT) - higher_price
    return higher_price, extra_quantity, result.extra_billed - higher_price - extra_quantity


def _money(value: Decimal | float | None, currency: str | None) -> str:
    if value is None:
        return "not read"
    number = Decimal(str(value))
    # At least two decimals, and more when the price has more.
    places = max(2, -number.normalize().as_tuple().exponent)
    amount = f"{number:,.{places}f}"
    return f"${amount}" if currency in (None, "USD") else f"{currency} {amount}"


def _count(value: Decimal | float | None) -> str:
    if value is None:
        return "not read"
    number = Decimal(str(value))
    return f"{number:,.0f}" if number == number.to_integral_value() else f"{number.normalize():,f}"


def _name(line: LineComparison) -> str:
    side = line.invoice or line.order
    return side.description or side.sku or "Line with no name"


def _result_for(item: LineItem, result: ComparisonResult, side: str) -> LineComparison | None:
    """The comparison line that a document line went into (repeated lines are added together)."""
    for line in result.lines:
        compared = getattr(line, side)
        if compared is None:
            continue
        if item.sku and compared.sku:
            if item.sku.strip().casefold() == compared.sku.strip().casefold():
                return line
        elif item.description == compared.description:
            return line
    return None


def _document(
    title: str,
    number: str | None,
    document: InvoiceSchema | PurchaseOrderSchema,
    result: ComparisonResult,
    side: str,
) -> str:
    rows = []
    for item in document.line_items:
        line = _result_for(item, result, side)
        differs = line is None or line.status is not Status.MATCH
        label = LABELS[line.status if line else Status.CHECK]
        tag = f'<span class="tag">{escape(label)}</span>' if differs else ""
        code = f'<span class="code">Item code {escape(item.sku)}</span>' if item.sku else ""
        mark = ' class="differs"' if differs else ""
        rows.append(
            f"<tr{mark}><td>{escape(item.description or 'No description')}{code}{tag}</td>"
            f'<td class="number">{_count(item.quantity)}</td>'
            f'<td class="number">{escape(_money(item.unit_price, document.currency))}</td>'
            f'<td class="number">{escape(_money(item.total, document.currency))}</td></tr>'
        )
    if document.total_amount is not None:
        total = escape(_money(document.total_amount, document.currency))
        rows.append(f'<tr><th colspan="3">Total</th><th class="number">{total}</th></tr>')
    heading = " ".join(filter(None, [title, number]))
    supplier = f"<p>From {escape(document.vendor_name)}</p>" if document.vendor_name else ""
    return (
        f"<section><h3>{escape(heading)}</h3>{supplier}<table>"
        '<tr><th>Item</th><th class="number">Qty</th><th class="number">Price</th>'
        f'<th class="number">Amount</th></tr>{"".join(rows)}</table></section>'
    )


def _explain(line: LineComparison, currency: str | None) -> str:
    """One result in plain words, with the figures that differ."""
    inv, po = line.invoice, line.order
    if line.status is Status.NOT_ON_PO:
        return f"Billed {_money(inv.amount, currency)}. You did not order it."
    if line.status is Status.NOT_ON_INVOICE:
        return "You ordered it. This invoice does not bill it."
    if line.status is Status.CHECK:
        return "The comparison cannot decide. Please look at this line yourself."
    if line.status is Status.MATCH:
        return "Same price and quantity as your order."
    said = []
    if line.status in (Status.PRICE, Status.PRICE_AND_QUANTITY):
        said.append(
            f"Billed at {_money(inv.unit_price, currency)} each, "
            f"ordered at {_money(po.unit_price, currency)}."
        )
    if line.status in (Status.QUANTITY, Status.PRICE_AND_QUANTITY):
        said.append(f"Billed {_count(inv.quantity)}, ordered {_count(po.quantity)}.")
        if inv.quantity < po.quantity:
            said.append("This may be a part shipment.")
    return " ".join(said)


def _unsure() -> str:
    """The made-up pair whose sizes disagree, run through the same comparison."""
    cases = json.loads((EXAMPLES / "cases.json").read_text(encoding="utf-8"))
    case = next(case for case in cases if case["id"] == "size")
    result = compare(
        InvoiceSchema.model_validate(case["invoice"]),
        PurchaseOrderSchema.model_validate(case["order"]),
    )
    (line,) = result.lines
    if line.status is not Status.CHECK:
        raise ValueError(f"the size example is no longer marked for a person: {line.status}")
    return (
        "<h2>When it is not sure, it says so</h2>"
        "<p>Another made-up pair. The item code is the same, but the sizes are not.</p>"
        f"<table><tr><th>Invoice says</th><td>{escape(line.invoice.description)}</td></tr>"
        f"<tr><th>Order says</th><td>{escape(line.order.description)}</td></tr>"
        f'<tr class="differs"><th>Result</th><td><strong>{LABELS[line.status]}</strong>'
        "</td></tr></table>"
    )


def _pdf_check() -> str:
    """The result of the recorded PDF run, whatever it was."""
    report = json.loads(PDF_REPORT.read_text(encoding="utf-8"))
    day = datetime.fromisoformat(report["date"])
    return (
        f"On {day:%B} {day.day}, {day.year}, a separate test read {report['correct']} of "
        f"{report['of']} simple made-up invoice and order pairs from PDF correctly."
    )


def render_page() -> str:
    """The whole page. Reads only the committed samples; same input, same bytes."""
    invoice = InvoiceSchema.model_validate_json((EXAMPLES / "invoice.json").read_bytes())
    order = PurchaseOrderSchema.model_validate_json((EXAMPLES / "purchase_order.json").read_bytes())
    result = compare(invoice, order)
    currency = invoice.currency

    found = sum(line.status is not Status.MATCH for line in result.lines)
    lines = "line needs" if found == 1 else "lines need"
    parts = "".join(
        f"<li>{escape(_money(part, currency))} {reason}</li>"
        for part, reason in zip(
            extra_parts(result),
            (
                "from a higher price",
                "from extra quantity",
                "from charges that are not on the order",
            ),
            strict=True,
        )
    )
    warnings = "".join(f"<li>{escape(warning)}</li>" for warning in result.warnings)
    if warnings:
        warnings = f"<p>Also check:</p><ul>{warnings}</ul>"
    rows = "".join(
        "<tr{}><td>{}</td><td><strong>{}</strong></td><td>{}</td></tr>".format(
            "" if line.status is Status.MATCH else ' class="differs"',
            escape(_name(line)),
            LABELS[line.status],
            escape(_explain(line, currency)),
        )
        for line in result.lines
    )
    # The byte order mark makes Excel read accented supplier names correctly.
    spreadsheet = base64.b64encode(to_csv(result).encode("utf-8-sig")).decode("ascii")

    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "<title>Does this invoice match what you ordered?</title>",
            f"<style>{STYLE}</style>",
            "</head>",
            "<body>",
            "<main>",
            "<h1>Does this invoice match what you ordered?</h1>",
            "<p>Both documents are made up. The results come from running the real comparison "
            "on them.</p>",
            '<div class="documents">',
            _document("Invoice", invoice.invoice_number, invoice, result, "invoice"),
            _document("Your purchase order", order.po_number, order, result, "order"),
            "</div>",
            f"<h2>{found} of {len(result.lines)} {lines} a look</h2>",
            '<p class="total">Possibly billed above the order: '
            f"{escape(_money(result.extra_billed, currency))}</p>",
            f"<ul>{parts}</ul>",
            warnings,
            "<h2>Line by line</h2>",
            f"<table><tr><th>Item</th><th>Result</th><th>Why</th></tr>{rows}</table>",
            _unsure(),
            "<h2>What you would receive</h2>",
            f'<p><a class="button" download="invoice-check.csv" '
            f'href="data:text/csv;charset=utf-8;base64,{spreadsheet}">'
            "Download this result as a spreadsheet file</a></p>",
            "<h2>What it does not do</h2>",
            "<ul>",
            "<li>It never pays or approves anything.</li>",
            "<li>It does not convert units, such as cases into single pieces.</li>",
            "<li>Its accuracy has not been measured on real invoices or PDFs.</li>",
            "<li>This page starts from typed-in data. It does not show a PDF being read. "
            f"{escape(_pdf_check())}</li>",
            "</ul>",
            "<h2>Try it on your own paperwork</h2>",
            "<p>Send five past invoices and their orders. I will show you what it read "
            "correctly and what it missed.</p>",
            "</main>",
            "</body>",
            "</html>",
            "",
        ]
    )


def main() -> int:
    """Write OUTPUT and print its path."""
    OUTPUT.write_bytes(render_page().encode("utf-8"))
    print(OUTPUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
