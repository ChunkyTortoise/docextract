"""Put right two ways a model misreads amounts, where the document itself proves the mistake.

* Invoices: the net amount due stored as the subtotal and the gross amount as the total.
* Receipts: "40.000" stored as 40 where the dot marks thousands, as in rupiah.

Both were seen in live runs on public documents (``docs/evidence``). Without proof in the
text nothing changes. Every change comes with a note, so that a person looks at it. Notes
hold no value from the document, because they are stored without redaction.
"""

from __future__ import annotations

import math
import re
from typing import Any

from app.text_match import parse_number

_CURRENCY = r"(?:(?:USD|EUR|GBP|CAD|AUD)\W{0,3})?"


def _beside(label: str) -> re.Pattern[str]:
    """The amount that follows a label or, as in some layouts, stands above it."""
    return re.compile(
        rf"(?:(?<![\w.,])(\d[\d.,]*)\W{{0,20}})?\b{label}\b"
        rf"(?:\W{{0,20}}{_CURRENCY}(\d[\d.,]*))?",
        re.IGNORECASE,
    )


_NET_LABEL = r"net\s+(?:amount|amt)\s+(?:due|payable)"
# "Net amount due in 30 days" is a payment term, not the label of an amount.
_TERM = r"\W{0,5}(?:(?:in|within|by|on|upon|before|after|date)\b|\d+ days?\b)"
_NET_DUE_BEFORE_AMOUNT = re.compile(
    rf"\b{_NET_LABEL}\b(?!{_TERM})\W{{0,20}}{_CURRENCY}(\d[\d.,]*)",
    re.IGNORECASE,
)
# The amount and the label each stand alone on a line: "Subtotal $986.00" has its own label.
_NET_DUE_BELOW_AMOUNT = re.compile(
    rf"^[^\w\n]*(?:(?:USD|EUR|GBP|CAD|AUD)[^\w\n]{{0,3}})?(\d[\d.,]*)[^\w\n]*\n"
    rf"\W{{0,20}}{_NET_LABEL}\b(?!{_TERM})[^\w\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
_REDUCTION = _beside(r"(?:commission|discount)")
_SUBTOTAL = re.compile(rf"\bsub[ -]?total\b\W{{0,20}}{_CURRENCY}(\d[\d.,]*)", re.IGNORECASE)
_TAX = re.compile(
    r"\b(?:tax(?:es)?|vat|gst|hst|pst|qst|tva|iva|mwst|umsatzsteuer|v\.a\.t|t\.v\.a|i\.v\.a)\b"
    r"(?:\W{1,3}(?:amount|amt|total|due|payable|charges?|rate)\b){0,2}"
    rf"(?:\W{{0,3}}\d[\d.,]* ?%)?\W{{0,20}}{_CURRENCY}(\d[\d.,]*)",
    re.IGNORECASE,
)
# A reduction that depends on when the invoice is paid: the full amount is still the total.
_IF_PAID_EARLY = re.compile(
    r"\b(?:early|prompt)[ -]?pay|\b(?:cash|settlement) discount\b"
    r"|\b(?:if|when|unless|once)(?: \w+){0,3}? (?:pay|paid|payment|received)\b"
    r"|\bpay(?:ing)? (?:within|before|by(?! (?:check|cheque|card|credit|wire|ach|bank|mail|phone)\b))\b"
    r"|\b\d{1,3},? net \d{1,3}\b",
    re.IGNORECASE,
)
# Another sum to pay: tax or an old balance can come on top of the net amount.
_OTHER_DUE = re.compile(r"(?<!net )\b(?:amount|amt|total|balance) (?:due|payable)\b", re.IGNORECASE)

_AMOUNT = re.compile(r"(?:(?<![\w.,])|(?<=\bRp))\d[\d.,]*", re.IGNORECASE)
_RUPIAH = re.compile(r"\b(?:Rp|IDR)(?![a-z])", re.IGNORECASE)
# Currencies with three decimals, where "40.000" is forty.
_THREE_DECIMALS = re.compile(
    r"(?<![A-Za-z])(?:KWD|BHD|OMR|JOD|TND|IQD|LYD|DT|[KBJL]\.?D|R\.?O)(?![A-Za-z])"
    r"|[در]\.\s?[كبأاتعل]",
    re.IGNORECASE,
)
_RECEIPT_MONEY = ("subtotal", "tax_amount", "tip_amount", "total")
_ITEM_MONEY = ("unit_price", "total")


def correct_amounts(
    doc_type: str, data: dict[str, Any], text: str | None
) -> tuple[dict[str, Any], list[str]]:
    """Return *data* with proven mistakes put right, and a note for each. *data* is not changed."""
    lines = text or ""
    text = " ".join(lines.split())
    if doc_type == "invoice" and _net_and_gross_swapped(data, text, lines):
        swapped = {"subtotal": data["total_amount"], "total_amount": data["subtotal"]}
        return data | swapped, [
            "subtotal and total_amount were exchanged: the document prints the lower one as the "
            "net amount due"
        ]
    if doc_type == "receipt" and _thousands_read_as_decimals(data, text):
        return _times_1000(data), [
            "All amounts were multiplied by 1,000: the document prints them with a dot before "
            "the thousands"
        ]
    return data, []


def _net_and_gross_swapped(data: dict[str, Any], text: str, lines: str) -> bool:
    net, gross = _number(data.get("subtotal")), _number(data.get("total_amount"))
    discount = _number(data.get("discount_amount"))
    if net is None or gross is None or discount is None or discount <= 0 or net <= 0:
        return False
    if data.get("tax_amount") or round(net + discount - gross, 4) != 0:
        return False
    if _OTHER_DUE.search(text) or any(_printed(_TAX, text)):
        return False
    if _IF_PAID_EARLY.search(text):
        return False
    # The model read the subtotal as it is printed, so it exchanged nothing.
    if net in _printed(_SUBTOTAL, text):
        return False
    # The difference has to be printed as a reduction: tax or freight would be added to the net.
    if discount not in _printed(_REDUCTION, text):
        return False
    labelled = _printed(_NET_DUE_BEFORE_AMOUNT, text) | _printed(_NET_DUE_BELOW_AMOUNT, lines)
    return net in labelled and gross not in labelled


def _printed(pattern: re.Pattern[str], text: str) -> set[float]:
    """Every reading of the numbers that *pattern* captures in *text*."""
    return {
        reading
        for match in pattern.finditer(text)
        for token in match.groups()
        if token
        for reading in parse_number(token)
    }


def _thousands_read_as_decimals(data: dict[str, Any], text: str) -> bool:
    """True when every amount is printed only as a group of thousands, and the dot is proven."""
    if data.get("currency") not in (None, "", "IDR"):
        return False
    money = _receipt_money(data)
    if not money or not data.get("total") or _THREE_DECIMALS.search(text):
        return False
    grouped: dict[str, set[int]] = {".": set(), ",": set()}
    plain: set[float] = set()
    for match in _AMOUNT.finditer(text):
        token = match[0].strip(".,")
        if group := re.fullmatch(r"\d{1,3}([.,])\d{3}", token):
            grouped[group[1]].add(int(token.replace(group[1], "")))
        elif re.fullmatch(r"\d+(?:[.,]\d{1,2})?", token):
            plain.update(parse_number(token))
    # The same amount printed as 20.000 and as 20,000 can only be twenty thousand.
    if not (_RUPIAH.search(text) or grouped["."] & grouped[","]):
        return False
    printed = grouped["."] | grouped[","]
    return all(
        amount is not None and amount not in plain and round(amount * 1000, 4) in printed
        for amount in money
    )


def _receipt_money(data: dict[str, Any]) -> list[float | None]:
    """Every amount on the receipt that is not empty or zero. None stands for an unreadable one."""
    values = [data.get(name) for name in _RECEIPT_MONEY]
    items = data.get("items") or []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return [None]
    values += [item.get(name) for item in items for name in _ITEM_MONEY]
    return [_number(value) for value in values if value is not None and value != 0]


def _times_1000(data: dict[str, Any]) -> dict[str, Any]:
    def scaled(row: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
        return row | {name: round(row[name] * 1000, 4) for name in names if row.get(name)}

    fixed = scaled(data, _RECEIPT_MONEY)
    if data.get("items"):
        fixed["items"] = [scaled(item, _ITEM_MONEY) for item in data["items"]]
    return fixed


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)
