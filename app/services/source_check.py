"""Look up the header values of an extraction in the text of its document.

A top-level identifier, date or money amount that the data holds and the text prints
nowhere was made up, worked out or misread, so the record needs a person.

**A value that is found is not therefore right.** The model may have taken it from the
wrong box, and a small number can match a quantity, a page number or a part of a date.
This check only says that a value could not be found.

Not looked up: free text (names, addresses, notes, payment terms), currency and other
normalized labels, values that are empty or zero, and anything inside a list, so no line
items. A minus sign is not compared, because documents print one in too many ways.
Anything that cannot be checked (no text, a value of the wrong kind) is a problem, never
a pass. Messages name the field and never the value, because they are stored unredacted.

The offsets of a found value point at the first matching place in the text that was
passed in. Standard library only.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.text_match import (
    MONTH_ALT,
    MONTHS,
    NUM_TOKEN_RE,
    OCR_NUM_TOKEN_RE,
    date_readings,
    lower_same_length,
    mk_date,
    ocr_date_text,
    ocr_digits,
    parse_number,
    value_as_date,
)

IDENTIFIER_FIELDS = (
    "invoice_number",
    "po_number",
    "receipt_number",
    "document_number",
    "mrn",
    "account_number",
)
DATE_FIELDS = (
    "invoice_date",
    "due_date",
    "order_date",
    "delivery_date",
    "transaction_date",
    "statement_period_start",
    "statement_period_end",
    "date_of_birth",
    "expiry_date",
    "issue_date",
    "visit_date",
)
MONEY_FIELDS = (
    "subtotal",
    "tax_amount",
    "discount_amount",
    "tip_amount",
    "total_amount",
    "total",
    "opening_balance",
    "closing_balance",
    "total_credits",
    "total_debits",
)

# Amounts written straight after a currency code, "EUR1.080,00" or "Rp25.000".
_CURRENCY_CODES = ("USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "CNY", "INR", "MXN", "Rs", "Rp")
_CODED_NUM_RE = re.compile(
    "(?:" + "|".join(rf"(?<=\b{code})" for code in _CURRENCY_CODES) + r")\d[\d.,]*"
)
# "1 080,00", "1 080" with a no-break space, and "1'080.00". A plain space counts only
# before decimals, or two columns of a table would read as one number.
# At most four groups, because an open-ended run takes quadratic time on a long line.
_GROUPED_NUM_RE = re.compile(
    r"(?<![\w.,])\d{1,3}(?:(?:[\u00a0\u202f']\d{3}){1,4}(?:[.,]\d{1,2})?|(?: \d{3}){1,4}[.,]\d{2})(?![\w])"
)
# Printed date forms the offline eval does not read: "15-Mar-24" and "Jan 15 '24".
_DAY_MONTH_SHORT_YEAR_RE = re.compile(rf"\b(\d{{1,2}})[\s\-]+({MONTH_ALT})\.?[\s\-]+'?(\d{{2}})\b")
_MONTH_DAY_SHORT_YEAR_RE = re.compile(rf"\b({MONTH_ALT})\.?[\s\-]*(\d{{1,2}}),?\s*'(\d{{2}})\b")
_MONTH_HYPHEN_RE = re.compile(rf"\b({MONTH_ALT})-(\d{{1,2}})-(\d{{4}})\b")

# A longer text is searched up to here. The model reads far less of it, so the record of such
# a document goes to review already, and an open-ended search could exhaust the worker's memory.
MAX_SEARCHED_CHARS = 200_000

_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2212"
_LOOK_ALIKES = ("0Oo", "1lI|")


@dataclass(frozen=True)
class Problem:
    field: str
    rule: str
    message: str


@dataclass(frozen=True)
class Found:
    field: str
    start: int
    end: int


@dataclass
class SourceCheck:
    problems: list[Problem] = field(default_factory=list)
    found: list[Found] = field(default_factory=list)


def check_source(data: dict[str, Any], text: str | None) -> SourceCheck:
    """Look up every header identifier, date and money amount of *data* in *text*."""
    result = SourceCheck()
    text = text or ""
    missing = "is not printed in the text that was read"
    if len(text) > MAX_SEARCHED_CHARS:
        # Up to the last space, so that no number is cut into a shorter one.
        words = text[:MAX_SEARCHED_CHARS].rsplit(maxsplit=1)
        text = words[0] if len(words) == 2 else ""
        missing = (
            f"is not printed in the first {MAX_SEARCHED_CHARS:,} characters, the part searched"
        )
    index = _Index(text)
    # Each finder takes what its own reader returns.
    kinds: tuple[tuple[tuple[str, ...], Any, Any, str], ...] = (
        (IDENTIFIER_FIELDS, _identifier_wanted, index.find_identifier, "a single value"),
        (DATE_FIELDS, _date_wanted, index.find_date, "a date"),
        (MONEY_FIELDS, _money_wanted, index.find_amount, "a number"),
    )
    for names, wanted_from, find, kind in kinds:
        for name in names:
            value = data.get(name)
            if value is None or (isinstance(value, str | list | dict) and not value):
                continue
            if isinstance(value, str) and not value.strip():
                continue
            wanted = wanted_from(value)
            if wanted is None:
                _add(result, name, "UNREADABLE_VALUE", f"is not {kind}, so it was not looked up")
            elif wanted == "" or wanted == [0.0]:
                continue
            elif not index.text.strip():
                _add(result, name, "NO_SOURCE_TEXT", "could not be looked up: there is no text")
            elif span := find(wanted):
                result.found.append(Found(name, *span))
            else:
                _add(result, name, "NOT_IN_TEXT", missing)
    return result


def _add(result: SourceCheck, name: str, rule: str, what: str) -> None:
    result.problems.append(Problem(name, rule, f"{name} {what}"))


# What to look for, from a stored value. None means the value is of the wrong kind.


def _identifier_wanted(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():
            value = int(value)
    return "" if value == 0 else str(value)


def _date_wanted(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) else None


def _money_wanted(value: Any) -> list[float] | None:
    """Every amount the value can stand for, without its sign."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return [abs(float(value))] if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    bare = re.sub(r"[\s$€£¥()+\-]", "", value)
    if not re.fullmatch(r"\d[\d.,]*", bare):
        return None
    return parse_number(bare) or None


class _Index:
    """The dates and numbers of one document, each with its place in the text."""

    def __init__(self, text: str) -> None:
        self.text = text
        # Exact readings come before those that need a scan's look-alikes undone.
        self.numbers = [*self._numbers(), *self._ocr_numbers()]
        self.dates = [*_dates(text), *_dates(ocr_date_text(text))]

    def _numbers(self) -> Iterator[tuple[float, int, int]]:
        for pattern in (NUM_TOKEN_RE, _CODED_NUM_RE, _GROUPED_NUM_RE):
            for match in pattern.finditer(self.text):
                token = match[0].rstrip(".,")
                digits = re.sub(r"[\s']", "", token)
                for number in parse_number(digits):
                    yield abs(number), match.start(), match.start() + len(token)

    def _ocr_numbers(self) -> Iterator[tuple[float, int, int]]:
        for match in OCR_NUM_TOKEN_RE.finditer(self.text):
            token = match[0].rstrip(".,")
            if re.search(r"\d", token):
                for number in parse_number(ocr_digits(token)):
                    yield abs(number), match.start(), match.start() + len(token)

    def find_amount(self, wanted: list[float]) -> tuple[int, int] | None:
        for number, start, end in self.numbers:
            if any(abs(number - value) <= 0.005 for value in wanted):
                return start, end
        return None

    def find_date(self, value: str) -> tuple[int, int] | None:
        wanted = _value_dates(value)
        if not wanted:
            return self.find_identifier(value)  # "upon receipt" and the like
        return next(((start, end) for day, start, end in self.dates if day in wanted), None)

    def find_identifier(self, value: str) -> tuple[int, int] | None:
        """The value as a whole word, whatever its case, spacing or kind of dash."""
        chars = [c for c in value if not c.isspace()]
        for look_alikes in ((), _LOOK_ALIKES):
            parts = []
            for char in chars:
                group = next((g for g in (_DASHES, *look_alikes) if char in g), None)
                parts.append(f"[{re.escape(group)}]" if group else re.escape(char))
            pattern = r"[^\S\n]*".join(parts)
            if chars[0].isalnum():
                pattern = r"(?<![^\W_])" + pattern
            if chars[-1].isalnum():
                pattern += r"(?![^\W_])"
            if match := re.search(pattern, self.text, re.IGNORECASE):
                return match.span()
        return None


def _years(printed: str, month: int, day: int) -> Iterator[date]:
    """A two-digit year can be either century: a birth date and a due date differ."""
    centuries = (1900, 2000) if len(printed) == 2 else (0,)
    for century in centuries:
        if found := mk_date(century + int(printed), month, day):
            yield found


def _dates(text: str) -> Iterator[tuple[date, int, int]]:
    for year, month, day, start, end in date_readings(text):
        for found in _years(year, month, day):
            yield found, start, end
    lowered = lower_same_length(text)
    for match in _DAY_MONTH_SHORT_YEAR_RE.finditer(lowered):
        for found in _years(match[3], MONTHS[match[2]], int(match[1])):
            yield found, *match.span()
    for pattern in (_MONTH_DAY_SHORT_YEAR_RE, _MONTH_HYPHEN_RE):
        for match in pattern.finditer(lowered):
            for found in _years(match[3], MONTHS[match[1]], int(match[2])):
                yield found, *match.span()


def _value_dates(value: str) -> set[date]:
    """The dates an extracted value can stand for, when all of it is one date."""
    if found := value_as_date(value):
        return set(found)
    return {day for day, start, end in _dates(value) if (start, end) == (0, len(value))}
