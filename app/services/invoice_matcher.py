"""Compare a supplier invoice with its purchase order, line by line.

Pure functions, no model call and no database. The result is a list of differences for a
person to review; nothing here approves or pays an invoice. Whatever cannot be decided
(an unread value, two possible order lines, a similar but different description) is
reported as ``Status.CHECK``, never as a match.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from app.schemas.document_types import InvoiceSchema, LineItem, PurchaseOrderSchema

CENT = Decimal("0.01")
SIMILAR = 0.6
_COMPANY_SUFFIXES = {"inc", "llc", "ltd", "co", "corp", "company", "limited", "incorporated"}


class Status(StrEnum):
    MATCH = "match"
    PRICE = "price differs"
    QUANTITY = "quantity differs"
    PRICE_AND_QUANTITY = "price and quantity differ"
    NOT_ON_PO = "not on the order"
    NOT_ON_INVOICE = "not on the invoice"
    CHECK = "check by hand"


@dataclass
class _Line:
    """One or more document lines for the same item, added together."""

    sku: str
    description: str
    quantity: Decimal | None
    unit_price: Decimal | None
    problems: list[str] = field(default_factory=list)

    @property
    def sku_key(self) -> str:
        return _sku_key(self.sku)

    @property
    def tokens(self) -> Counter[str]:
        return _tokens(self.description)


@dataclass
class LineComparison:
    status: Status
    invoice: _Line | None = None
    order: _Line | None = None
    matched_by: str = ""
    note: str = ""


@dataclass
class ComparisonResult:
    lines: list[LineComparison]
    warnings: list[str]

    @property
    def needs_review(self) -> bool:
        """True unless there is at least one line and everything agreed."""
        return (
            not self.lines
            or bool(self.warnings)
            or any(line.status is not Status.MATCH for line in self.lines)
        )

    @property
    def extra_billed(self) -> Decimal:
        """Amount billed above the order. Underbilling is not netted off; CHECK lines are left out."""
        total = Decimal(0)
        for line in self.lines:
            inv, po = line.invoice, line.order
            if line.status in (Status.CHECK, Status.MATCH) or inv is None:
                continue
            if inv.quantity is None or inv.unit_price is None:
                continue
            if po is None:
                total += inv.quantity * inv.unit_price
            elif po.quantity is not None and po.unit_price is not None:
                total += max((inv.unit_price - po.unit_price) * inv.quantity, Decimal(0))
                total += max((inv.quantity - po.quantity) * po.unit_price, Decimal(0))
        return total.quantize(CENT)


def _decimal(value: float | None) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _sku_key(sku: str | None) -> str:
    return re.sub(r"[\W_]+", "", sku or "").casefold()


def _tokens(text: str | None) -> Counter[str]:
    return Counter(re.findall(r"\d+(?:\.\d+)?|[^\W\d_]+", (text or "").casefold()))


def _similarity(a: Counter[str], b: Counter[str]) -> float:
    """1.0 for the same words in any order; 0 when a number differs (7 in is not 9 in)."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if {t: n for t, n in a.items() if t[0].isdigit()} != {
        t: n for t, n in b.items() if t[0].isdigit()
    }:
        return 0.0
    return (a & b).total() / (a | b).total()


def _group(items: Iterable[LineItem]) -> list[_Line]:
    """Add up repeated lines for one item, keeping any problem found on a single line."""
    groups: dict[object, list[LineItem]] = {}
    for index, item in enumerate(items):
        key: object = _sku_key(item.sku) or frozenset(_tokens(item.description).items()) or index
        groups.setdefault(key, []).append(item)

    lines = []
    for members in groups.values():
        quantities = [_decimal(m.quantity) for m in members]
        prices = [_decimal(m.unit_price) for m in members]
        problems = []
        for member, qty, price in zip(members, quantities, prices, strict=True):
            total = _decimal(member.total)
            if qty is not None and price is not None and total is not None:
                if abs(qty * price - total) > CENT:
                    problems.append(f"line total {total} is not {qty} x {price}")
        if len(set(prices)) > 1:
            problems.append("listed at more than one price")
        known = [q for q in quantities if q is not None]
        lines.append(
            _Line(
                sku=next((m.sku for m in members if m.sku), ""),
                description=next((m.description for m in members if m.description), ""),
                quantity=sum(known, Decimal(0)) if len(known) == len(members) else None,
                unit_price=prices[0] if len(set(prices)) == 1 else None,
                problems=problems,
            )
        )
    return lines


def _compare_pair(inv: _Line, po: _Line, matched_by: str, tolerance: Decimal) -> LineComparison:
    notes = [f"invoice {p}" for p in inv.problems] + [f"order {p}" for p in po.problems]
    undecided = False

    price_differs = quantity_differs = False
    if inv.unit_price is None or po.unit_price is None:
        undecided = True
        notes.append("no single unit price to compare")
    else:
        price_differs = abs(inv.unit_price - po.unit_price) > tolerance
    if inv.quantity is None or po.quantity is None:
        undecided = True
        notes.append("quantity could not be read")
    else:
        quantity_differs = inv.quantity != po.quantity
        if inv.quantity < po.quantity:
            notes.append("billed less than ordered, possibly a part shipment")

    if undecided:
        status = Status.CHECK
    elif price_differs and quantity_differs:
        status = Status.PRICE_AND_QUANTITY
    elif price_differs:
        status = Status.PRICE
    elif quantity_differs:
        status = Status.QUANTITY
    else:
        status = Status.CHECK if notes else Status.MATCH
    return LineComparison(status, inv, po, matched_by, "; ".join(notes))


def _compare_lines(
    invoice: list[_Line], order: list[_Line], tolerance: Decimal
) -> list[LineComparison]:
    results: dict[int, LineComparison] = {}
    open_po = dict(enumerate(order))

    by_sku = {line.sku_key: i for i, line in open_po.items() if line.sku_key}
    for i, inv in enumerate(invoice):
        j = by_sku.get(inv.sku_key) if inv.sku_key else None
        if j is not None and j in open_po:
            results[i] = _compare_pair(inv, open_po.pop(j), "sku", tolerance)

    # Same words first, so a similar line cannot take an order line that another line fits exactly.
    for threshold in (1.0, SIMILAR):
        for i, inv in enumerate(invoice):
            if i in results:
                continue
            scores = {
                j: _similarity(inv.tokens, po.tokens)
                for j, po in open_po.items()
                if not (inv.sku_key and po.sku_key)
            }
            best = max(scores.values(), default=0.0)
            if best < threshold:
                continue
            candidates = [j for j, score in scores.items() if score == best]
            if len(candidates) > 1:
                results[i] = LineComparison(
                    Status.CHECK, inv, note="more than one order line fits this description"
                )
                continue
            pair = _compare_pair(inv, open_po.pop(candidates[0]), "description", tolerance)
            if best < 1.0:
                pair.note = "; ".join(
                    filter(None, ["descriptions are similar, not the same", pair.note])
                )
                pair.status = Status.CHECK
            results[i] = pair

    for i, inv in enumerate(invoice):
        if i not in results:
            results[i] = LineComparison(Status.NOT_ON_PO, inv, note="; ".join(inv.problems))
    lines = [results[i] for i in range(len(invoice))]
    lines += [LineComparison(Status.NOT_ON_INVOICE, order=po) for po in open_po.values()]
    return lines


def _header_warnings(invoice: InvoiceSchema, order: PurchaseOrderSchema) -> list[str]:
    warnings = []

    def company(name: str | None) -> set[str]:
        return set(_tokens(name)) - _COMPANY_SUFFIXES

    a, b = company(invoice.vendor_name), company(order.vendor_name)
    if a and b and a != b:
        warnings.append(
            f"Supplier names differ: {invoice.vendor_name!r} on the invoice, "
            f"{order.vendor_name!r} on the order"
        )

    subtotal = _decimal(invoice.subtotal)
    totals = [_decimal(item.total) for item in invoice.line_items]
    known = [t for t in totals if t is not None]
    if subtotal is not None and totals and len(known) == len(totals):
        line_sum = sum(known, Decimal(0))
        if abs(line_sum - subtotal) > CENT:
            warnings.append(f"Invoice lines add up to {line_sum}, but the subtotal is {subtotal}")

    total = _decimal(invoice.total_amount)
    if subtotal is not None and total is not None:
        tax = _decimal(invoice.tax_amount) or Decimal(0)
        discount = abs(_decimal(invoice.discount_amount) or Decimal(0))
        expected = subtotal + tax - discount
        if abs(expected - total) > CENT:
            warnings.append(
                f"Invoice total is {total}, but subtotal, tax and discount give {expected} "
                "(shipping or a fee may explain it)"
            )
    return warnings


def compare(
    invoice: InvoiceSchema,
    order: PurchaseOrderSchema,
    price_tolerance: Decimal | str = Decimal(0),
) -> ComparisonResult:
    """Compare an invoice with the order it belongs to. The caller chooses the pair."""
    tolerance = Decimal(price_tolerance)
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError("price_tolerance must be zero or a positive number")

    lines = _compare_lines(_group(invoice.line_items), _group(order.line_items), tolerance)
    warnings = _header_warnings(invoice, order)
    if invoice.currency and order.currency and invoice.currency != order.currency:
        warnings.insert(
            0, f"Currency differs: {invoice.currency} on the invoice, {order.currency} on the order"
        )
        for line in lines:
            if line.invoice and line.order:
                line.status = Status.CHECK
                line.note = "; ".join(filter(None, ["currency differs", line.note]))
    if not invoice.line_items or not order.line_items:
        warnings.append("No line items were read from the invoice or the order")
    return ComparisonResult(lines, warnings)


CSV_FIELDS = [
    "result",
    "sku",
    "invoice_description",
    "order_description",
    "invoice_quantity",
    "order_quantity",
    "invoice_unit_price",
    "order_unit_price",
    "matched_by",
    "note",
]


def _safe(text: str) -> str:
    """Supplier text goes into a spreadsheet, so stop it from running as a formula."""
    return f"'{text}" if text.lstrip()[:1] in ("=", "+", "-", "@") else text


def _number(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def to_csv(result: ComparisonResult) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for line in result.lines:
        inv, po = line.invoice, line.order
        writer.writerow(
            {
                "result": line.status.value,
                "sku": _safe((inv.sku if inv else "") or (po.sku if po else "")),
                "invoice_description": _safe(inv.description) if inv else "",
                "order_description": _safe(po.description) if po else "",
                "invoice_quantity": _number(inv.quantity) if inv else "",
                "order_quantity": _number(po.quantity) if po else "",
                "invoice_unit_price": _number(inv.unit_price) if inv else "",
                "order_unit_price": _number(po.unit_price) if po else "",
                "matched_by": line.matched_by,
                "note": _safe(line.note),
            }
        )
    for warning in result.warnings:
        writer.writerow({"result": "check the document", "note": _safe(warning)})
    return out.getvalue()
