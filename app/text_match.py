"""Finding numbers and dates as a document prints them. Standard library only.

Used by ``app/services/source_check.py`` and by the offline eval
(``autoresearch/grounding.py``). It sits outside ``app.services`` so that the eval can
import it on a machine with no packages installed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date

MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))

NUM_TOKEN_RE = re.compile(r"(?<![\w])[-+]?\d[\d.,]*")
OCR_NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[0-9OoIl|][0-9OoIl|.,]*(?![A-Za-z])")
_ISO_VALUE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ][\d:.]+Z?)?$")
_DMY_VALUE_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$")


def parse_number(tok: str) -> list[float]:
    """Return every reading of a printed number (US and EU separators)."""
    tok = tok.strip(".,")
    if not tok or not re.search(r"\d", tok):
        return []
    seps = [c for c in tok if c in ",."]
    if not seps:
        styles = [("", ".")]
    elif len(set(seps)) == 2:
        # Both separators present: the last one is the decimal mark.
        styles = [(",", ".")] if seps[-1] == "." else [(".", ",")]
    elif re.fullmatch(r"[-+]?\d{1,3}([.,]\d{3})+", tok):
        # "1,250" / "1.250": a thousands separator, or (single group) a decimal mark.
        styles = [(seps[0], "#")] + ([("#", seps[0])] if len(seps) == 1 else [])
    else:
        # One kind of separator, not grouping thousands: it is the decimal mark.
        styles = [("#", seps[0])]
    readings: set[float] = set()
    for thousands, decimal in styles:
        t = tok.replace(thousands, "") if thousands else tok
        t = t.replace(decimal, ".") if decimal != "." else t
        try:
            readings.add(float(t))
        except ValueError:
            continue
    return sorted(readings)


def ocr_digits(tok: str) -> str:
    """Read the letters a scan confuses with 0 and 1 as digits. The length does not change."""
    return (
        tok.replace("O", "0")
        .replace("o", "0")
        .replace("I", "1")
        .replace("l", "1")
        .replace("|", "1")
    )


def ocr_date_text(source: str) -> str:
    """*source* with an O next to a digit or a date separator read as 0. Same length."""
    return re.sub(r"(?<=[\d/.\-])[Oo]|[Oo](?=[\d/.\-])", "0", source)


def lower_same_length(s: str) -> str:
    """Lower case that keeps every character position (a few letters lower to two)."""
    return "".join(low if len(low := c.lower()) == 1 else c for c in s)


def mk_date(y: int, m: int, d: int) -> date | None:
    if y < 100:
        y += 2000
    try:
        return date(y, m, d)
    except ValueError:
        return None


def date_readings(source: str) -> Iterator[tuple[str, int, int, int, int]]:
    """Every printed date as (year as printed, month, day, start, end).

    A date such as 3/4/2024 is read both month first and day first. A reading that is not
    a calendar date is left to the caller, who passes it to ``mk_date``.
    """
    s = lower_same_length(source)
    for m in re.finditer(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", s):
        yield m[1], int(m[2]), int(m[3]), *m.span()
    for m in re.finditer(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b", s):
        a, b = int(m[1]), int(m[2])
        for month, day in ((a, b), (b, a)):  # month-first and day-first both accepted
            yield m[3], month, day, *m.span()
    for m in re.finditer(rf"\b({MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", s):
        yield m[3], MONTHS[m[1]], int(m[2]), *m.span()
    for m in re.finditer(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s\-]+({MONTH_ALT})\.?,?[\s\-]+(\d{{4}})\b", s
    ):
        yield m[3], MONTHS[m[2]], int(m[1]), *m.span()


def value_as_date(value: str) -> list[date]:
    """The calendar dates an extracted ISO or day-month-year value can stand for."""
    v = value.strip()
    if m := _ISO_VALUE_RE.match(v):
        dt = mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return [dt] if dt else []
    if m := _DMY_VALUE_RE.match(v):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return [dt for dt in (mk_date(y, b, a), mk_date(y, a, b)) if dt]
    return []
