"""Compare a supplier invoice with its purchase order, line by line.

Pure functions, no model call and no database. The result is a list of differences for a
person to review; nothing here approves or pays an invoice. An invoice line that cannot be
decided (an unread value, two possible order lines, a similar but different description, one
item code with conflicting descriptions) is reported as ``Status.CHECK``, never as a match.
Under one item code, extra words on one side only are read as more detail. An order line that
an undecided line could belong to is not simply missing, so its note says so.
"""

from __future__ import annotations

import csv
import functools
import io
import itertools
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.schemas.document_types import InvoiceSchema, LineItem, PurchaseOrderSchema

CENT = Decimal("0.01")
SIMILAR = 0.6
PACK_ROUNDING = Decimal("0.02")  # how far a price ratio may be from a whole pack size
UNIT_AMOUNT_GAP = Decimal("0.10")  # how far apart line amounts in other units may be
_COMPANY_SUFFIXES = {"inc", "llc", "ltd", "co", "corp", "company", "limited", "incorporated"}
_PLACEHOLDER_CODES = {"na", "none", "null", "nil", "tbd", "unknown"}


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
    amount: Decimal | None = None
    problems: list[str] = field(default_factory=list)
    skus: list[str] = field(default_factory=list)  # every real code and description added together
    descriptions: list[str] = field(default_factory=list)

    @property
    def one_item(self) -> bool:
        """False when the lines added together may be different items."""
        return len({_written_code(sku) for sku in self.skus}) <= 1 and not any(
            _descriptions_conflict(a, b) for a, b in itertools.combinations(self.descriptions, 2)
        )

    @property
    def sku_key(self) -> str:
        return _sku_key(self.sku)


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
        """Amount billed above the order, per line never more than the line bills.

        Underbilling is not netted off; CHECK lines are left out.
        """
        total = Decimal(0)
        for line in self.lines:
            inv, po = line.invoice, line.order
            if line.status in (Status.CHECK, Status.MATCH) or inv is None:
                continue
            if po is None:
                total += max(inv.amount or Decimal(0), Decimal(0))
            elif inv.quantity is None or inv.unit_price is None:
                continue
            elif po.quantity is not None and po.unit_price is not None:
                extra = max((inv.unit_price - po.unit_price) * inv.quantity, Decimal(0))
                extra += max((inv.quantity - po.quantity) * po.unit_price, Decimal(0))
                total += min(extra, max(_compared_amount(inv, on_order=False), Decimal(0)))
        return total.quantize(CENT)


def _decimal(value: float | None) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _sku_key(sku: str | None) -> str:
    key = re.sub(r"[\W_]+", "", sku or "").casefold()
    return "" if key in _PLACEHOLDER_CODES else key


def _written_code(sku: str) -> str:
    """The code without case, spaces and hyphens, except a separator between two digits.

    _sku_key drops all punctuation to find candidates, so 1.5 and 15 share a key. Lines whose
    written codes differ may be different items.
    """
    text = re.sub(r"[\s_\-\u2010-\u2015]+", " ", sku.casefold())
    return re.sub(r"(?<!\d) | (?!\d)", "", text)


def _tokens(text: str | None) -> Counter[str]:
    return Counter(_words(text))


@functools.lru_cache(maxsize=8192)
def _words(text: str | None) -> tuple[str, ...]:
    """Words in order. A letter prefix stays on its number (M8), as does an inch or foot mark.

    A number may start with its decimal point: .5 is 0.5, not 5.
    """
    words = re.findall(
        r"""(?:\.|(?<!\S),)\d+(?:[.,/]\d+)*"""
        r"""|[^\W\d_]*\d+(?:[.,/]\d+)*|(?<=\d)["'\u2019\u201d\u2032\u2033]|[^\W\d_]+""",
        (text or "").casefold(),
    )
    return tuple(f"0{word}" if word[0] in ".," else word for word in words)


def _sizes(text: str | None) -> tuple[tuple[str, str], ...]:
    """Each number with the word after it, in order: 10 ft 6 in is not 6 ft 10 in."""
    words = _words(text)
    return tuple(
        (word, following)
        for word, following in zip(words, [*words[1:], ""], strict=True)
        if _has_digit(word)
    )


def _has_digit(word: str) -> bool:
    return any(c.isdigit() for c in word)


def _similarity(first: str, second: str) -> float:
    """1.0 for the same words and sizes; 0 when a number differs (7 in is not 9 in)."""
    a, b = _tokens(first), _tokens(second)
    if not a or not b:
        return 0.0
    if a == b:
        # Same words, but the sizes may belong to different parts, so a person decides.
        return 1.0 if _sizes(first) == _sizes(second) else 0.99
    if {t: n for t, n in a.items() if _has_digit(t)} != {
        t: n for t, n in b.items() if _has_digit(t)
    }:
        return 0.0
    return (a & b).total() / (a | b).total()


def _best_similarity(inv: _Line, po: _Line) -> float:
    """The best score of any description on one side with any on the other."""
    pairs = itertools.product(inv.descriptions, po.descriptions)
    return max((_similarity(ours, theirs) for ours, theirs in pairs), default=0.0)


def _descriptions_conflict(first: str, second: str) -> bool:
    """True when two descriptions of one item code may name different items or sizes.

    Words on one side only are more detail. It is a conflict when each side has a word the
    other lacks, when the numbers differ, or when a shared number has another unit.
    """
    a, b = set(_words(first)), set(_words(second))
    if not a or not b:
        return False
    if not (a <= b or b <= a):
        return True
    sizes_a, sizes_b = _sizes(first), _sizes(second)
    if [number for number, _ in sizes_a] != [number for number, _ in sizes_b]:
        return True
    return any(
        unit_a != unit_b and unit_a in b and unit_b in a
        for (_, unit_a), (_, unit_b) in zip(sizes_a, sizes_b, strict=True)
    )


def _group(items: Iterable[LineItem]) -> list[_Line]:
    """Add up repeated lines for one item, keeping any problem found on a single line."""
    groups: dict[object, list[LineItem]] = {}
    for index, item in enumerate(items):
        words = frozenset(_tokens(item.description).items())
        key: object = _sku_key(item.sku) or (words and (words, _sizes(item.description))) or index
        groups.setdefault(key, []).append(item)

    lines = []
    for members in groups.values():
        quantities = [_decimal(m.quantity) for m in members]
        prices = [_decimal(m.unit_price) for m in members]
        problems = []
        amounts = []
        for member, qty, price in zip(members, quantities, prices, strict=True):
            total = _decimal(member.total)
            product = qty * price if qty is not None and price is not None else None
            amounts.append(total if total is not None else product)
            if product is not None and total is not None and abs(product - total) > CENT:
                problems.append(f"line total {total} is not {qty} x {price}")
        if len(set(prices)) > 1:
            problems.append("listed at more than one price")
        skus = list(dict.fromkeys(m.sku for m in members if m.sku and _sku_key(m.sku)))
        if len({sku.strip().casefold() for sku in skus}) > 1:
            problems.append("has item codes that differ in punctuation")
        descriptions = [m.description for m in members if m.description and _tokens(m.description)]
        if any(_similarity(descriptions[0], other) < 1.0 for other in descriptions[1:]):
            listed = ", ".join(repr(d) for d in dict.fromkeys(descriptions))
            problems.append(f"has different descriptions under one item code: {listed}")
        known_amounts = [a for a in amounts if a is not None]
        known = [q for q in quantities if q is not None]
        lines.append(
            _Line(
                sku=next((m.sku for m in members if m.sku), ""),
                description=next((m.description for m in members if m.description), ""),
                quantity=sum(known, Decimal(0)) if len(known) == len(members) else None,
                unit_price=prices[0] if len(set(prices)) == 1 else None,
                amount=(
                    sum(known_amounts, Decimal(0)) if len(known_amounts) == len(members) else None
                ),
                problems=problems,
                skus=skus,
                descriptions=list(dict.fromkeys(m.description for m in members if m.description)),
            )
        )
    return lines


def _may_count_in_other_units(inv: _Line, po: _Line) -> bool:
    """True when one document may count cases and the other pieces.

    Either the line amounts are equal, or one unit price is a whole multiple of the other
    (the pack size), or the quantities are and the amounts are close. The higher price must be
    on the smaller quantity, and the line must not bill clearly more than the order.
    """
    if not inv.quantity or not po.quantity or not inv.unit_price or not po.unit_price:
        return False
    if min(inv.quantity, po.quantity, inv.unit_price, po.unit_price) < 0:
        return False
    if (inv.unit_price > po.unit_price) == (inv.quantity > po.quantity):
        return False
    billed = _compared_amount(inv, on_order=False)
    ordered = _compared_amount(po, on_order=True)
    if billed == ordered:
        return True
    if billed > ordered * (1 + UNIT_AMOUNT_GAP):
        return False
    if _whole_multiple(inv.unit_price, po.unit_price):
        return True
    close = billed >= ordered * (1 - UNIT_AMOUNT_GAP)
    return close and _whole_multiple(inv.quantity, po.quantity)


def _whole_multiple(first: Decimal, second: Decimal) -> bool:
    """True when one value is 2 or more times the other, give or take a rounded price."""
    ratio = max(first, second) / min(first, second)
    whole = ratio.to_integral_value(ROUND_HALF_UP)
    return whole >= 2 and abs(ratio - whole) <= whole * PACK_ROUNDING


def _compared_amount(line: _Line, *, on_order: bool) -> Decimal:
    """The printed line total, when a unit price rounded to the cent can explain any gap.

    When it conflicts with quantity times price, use the figure that cannot hide overbilling:
    the lower one for the order and the higher one for the invoice.
    """
    quantity = line.quantity or Decimal(0)
    product = quantity * (line.unit_price or Decimal(0))
    if line.amount is None:
        return product
    if abs(line.amount - product) <= max(CENT, abs(quantity) * CENT / 2):
        return line.amount
    return min(line.amount, product) if on_order else max(line.amount, product)


def _amount_text(line: _Line, *, on_order: bool) -> str:
    amount = _compared_amount(line, on_order=on_order)
    source = "" if amount == line.amount else " (quantity x price)"
    return f"{amount.quantize(CENT)}{source}"


def _compare_pair(inv: _Line, po: _Line, matched_by: str, tolerance: Decimal) -> LineComparison:
    notes = [f"invoice {p}" for p in inv.problems] + [f"order {p}" for p in po.problems]
    # One code for several items: which of them a difference belongs to is not known.
    undecided = not (inv.one_item and po.one_item)
    if matched_by == "sku":
        if _written_code(inv.sku) != _written_code(po.sku):
            undecided = True
            notes.append(f"item codes are written differently: {inv.sku!r} and {po.sku!r}")
        conflict = next(
            (
                (ours, theirs)
                for ours, theirs in itertools.product(inv.descriptions, po.descriptions)
                if _descriptions_conflict(ours, theirs)
            ),
            None,
        )
        if conflict:
            undecided = True
            notes.append(
                "same item code, but the descriptions may name different items: "
                f"{conflict[0]!r} and {conflict[1]!r}"
            )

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
    # 10 cases at 36 may be billed as 120 pieces at 3, or as 60 when half was shipped.
    if price_differs and quantity_differs and _may_count_in_other_units(inv, po):
        undecided = True
        notes.append(
            "the two documents may count in different units: "
            f"billed {_amount_text(inv, on_order=False)}, "
            f"ordered {_amount_text(po, on_order=True)}"
        )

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
    contested: dict[int, str] = {}  # order lines that several invoice lines fit
    possible: set[int] = set()  # order lines that an undecided invoice line could belong to
    open_po = dict(enumerate(order))

    by_sku = {line.sku_key: i for i, line in open_po.items() if line.sku_key}
    for i, inv in enumerate(invoice):
        j = by_sku.get(inv.sku_key) if inv.sku_key else None
        if j is not None and j in open_po:
            results[i] = _compare_pair(inv, open_po.pop(j), "sku", tolerance)

    # Same words first, so a similar line cannot take an order line that another line fits exactly.
    # Every fit is found before any line is assigned, so the order of the lines does not matter.
    for threshold in (1.0, SIMILAR):
        fits: dict[int, tuple[float, list[int]]] = {}
        for i, inv in enumerate(invoice):
            if i in results:
                continue
            scores = {
                j: _best_similarity(inv, po)
                for j, po in open_po.items()
                if not (inv.sku_key and po.sku_key)
            }
            best = max(scores.values(), default=0.0)
            if best >= threshold:
                fits[i] = best, [j for j, score in scores.items() if score == best]
        claims = Counter(j for _, candidates in fits.values() for j in candidates)
        for i, (best, candidates) in fits.items():
            inv, target = invoice[i], candidates[0]
            if len(candidates) > 1:
                possible.update(candidates)
                results[i] = LineComparison(
                    Status.CHECK, inv, note="more than one order line fits this description"
                )
            elif claims[target] > 1:
                contested[target] = (
                    "may be on the invoice: more than one line marked for checking fits it"
                )
                results[i] = LineComparison(
                    Status.CHECK, inv, note="more than one invoice line fits the same order line"
                )
            else:
                pair = _compare_pair(inv, open_po.pop(target), "description", tolerance)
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
    for j, po in open_po.items():
        if j in possible:
            note = "an invoice line marked for checking could be this order line"
            lines.append(LineComparison(Status.CHECK, order=po, note=note))
        else:
            notes = [contested[j]] if j in contested else []
            note = "; ".join(notes + [f"order {p}" for p in po.problems])
            lines.append(LineComparison(Status.NOT_ON_INVOICE, order=po, note=note))
    return lines


def _line_amount(item: LineItem) -> Decimal | None:
    """The line total, or quantity times price when the line does not state one."""
    total, quantity, price = map(_decimal, (item.total, item.quantity, item.unit_price))
    if total is None and quantity is not None and price is not None:
        return (quantity * price).quantize(CENT, ROUND_HALF_UP)
    return total


def _header_warnings(invoice: InvoiceSchema, order: PurchaseOrderSchema) -> list[str]:
    warnings = []

    def company(name: str | None) -> set[str]:
        return set(_tokens(name)) - _COMPANY_SUFFIXES

    for label, on_invoice, on_order in (
        ("Currency", invoice.currency, order.currency),
        ("Supplier name", invoice.vendor_name, order.vendor_name),
    ):
        if bool(on_invoice) != bool(on_order):
            source = "invoice" if on_invoice else "order"
            warnings.append(f"{label} was read only on the {source}, so it was not compared")

    a, b = company(invoice.vendor_name), company(order.vendor_name)
    if a and b and a != b:
        warnings.append(
            f"Supplier names differ: {invoice.vendor_name!r} on the invoice, "
            f"{order.vendor_name!r} on the order"
        )

    subtotal = _decimal(invoice.subtotal)
    total = _decimal(invoice.total_amount)
    amounts = [_line_amount(item) for item in invoice.line_items]
    known = [a for a in amounts if a is not None]
    line_sum = sum(known, Decimal(0)) if amounts and len(known) == len(amounts) else None
    if len(known) < len(amounts) and (subtotal is not None or total is not None):
        warnings.append(
            "An invoice line has no amount, so the invoice total was not checked against the lines"
        )
    if total is None and invoice.total_amount is not None:
        warnings.append("The invoice total could not be read, so it was not checked")
    if subtotal is not None and line_sum is not None:
        if abs(line_sum - subtotal) > CENT:
            warnings.append(f"Invoice lines add up to {line_sum}, but the subtotal is {subtotal}")

    base = subtotal if subtotal is not None else line_sum
    if base is not None and total is not None:
        tax = _decimal(invoice.tax_amount) or Decimal(0)
        discount = abs(_decimal(invoice.discount_amount) or Decimal(0))
        expected = base + tax - discount
        if abs(expected - total) > CENT:
            warnings.append(
                f"Invoice total is {total}, but the lines or subtotal, with tax and discount, give {expected} "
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
