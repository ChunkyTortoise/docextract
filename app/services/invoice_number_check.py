"""Check in the document text that an invoice number comes from an invoice-number box."""

from __future__ import annotations

import re

# OCR reads a capital I as l, 1 or |.
_INVOICE = r"(?:[il1|]nvoice|facture|factura)"
# "#", "No", "Nbr", and the "N°" or "Nº" of French and Spanish invoices.
_NO = r"(?:#|n[°º]|(?:no|nr|nbr|num|number)\b)"
# "Invoice #", "InvoiceNo", "Invoice-No", "Inv. No", "Inv:", "Tax Invoice Number", "Bill No".
# Not "Invoice Date".
_LABEL = re.compile(
    rf"(?<!\w)(?:(?:{_INVOICE}|inv|bill)[ .\-_/]{{0,3}}(?:{_NO}|(?:id|ref|reference)\b)\.?"
    r"|inv\b\.? ?:)",
    re.IGNORECASE,
)
# The number of a credit memo is stored as its invoice number. An invoice can also list a credit
# memo that was set off, so this label is never a reason to report a different number.
_CREDIT_LABEL = re.compile(rf"\bcredit (?:memo|note)[ .\-_/]{{0,3}}{_NO}", re.IGNORECASE)
# The word "Invoice" with nothing after it. It is also a page title, so it only counts right
# next to a number.
_BARE_LABEL = re.compile(rf"(?<!\w){_INVOICE}[\s:|]{{0,3}}$", re.IGNORECASE)
# "No:" or "#" alone, which says what it counts only through the line above.
_NO_ALONE = re.compile(rf"[\s|]*{_NO}[\s.:|#]*", re.IGNORECASE)
# A label for some number: "Order #", "Job No", "Account number", "Customer Ref".
_NUMBER_LABEL = re.compile(
    r"#|\bn[°º]|\b(?:no|nr|nbr|num|number|id|ref|reference|code|order|po|contract|estimate|account|job"
    r"|quote|customer|client)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"[\s:|.#]{0,20}([a-z0-9][\w/.\-]{0,60})", re.IGNORECASE)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}"
# 01/02/2024, 1,250.00, 27,500, 02-Jan-2024, Jan-02-2024
_DATE_OR_AMOUNT = re.compile(
    r"\d{1,4}([/.\-])\d{1,2}\1\d{1,4}"
    r"|(?:[\d.,]*\d[.,]\d\d|\d{1,3}(?:[.,]\d{3})+)[€$£¥]?"
    rf"|\d{{1,2}}[/.\-]?{_MONTH}[/.,\-]*(?:\d\d|\d{{4}})"
    rf"|{_MONTH}[/.\-]\d{{1,2}}[/.,\-]+(?:\d\d|\d{{4}})",
    re.IGNORECASE,
)
_ONE_FOR_I = re.compile(r"(?<!\w)1(?=nvoice|nv\b)", re.IGNORECASE)
_NAMES_ITSELF = re.compile(r"inv(?:oice)?[^a-z]*\d", re.IGNORECASE)

# Labels and values can be read as two separate blocks. This is how far up a label may be.
_LINES_UP = 12
# A number printed more often than this is looked up in its first places only.
_MAX_PLACES = 50


def invoice_number_problems(number: str, text: str) -> list[tuple[str, str]]:
    """Reasons to doubt an extracted invoice number, as (rule name, message).

    Empty when the number is not in the text, because there is nothing to compare. Messages
    leave out what the document says: they are stored without redaction.
    """
    # A word that starts with "1nv" is put right here and in the text, so both stay comparable.
    number = _ONE_FOR_I.sub("I", " ".join(number.split()))
    if not number:
        return []
    # A PDF can print a no-break space or a wide gap between "Invoice" and "No".
    lines = [" ".join(line.split()) for line in text.splitlines()]
    # Words with a digit are taken for values below, so an I read as 1 is put right first.
    lines = [_ONE_FOR_I.sub("I", line) for line in lines if any(c.isalnum() for c in line)]

    problems = []
    if not _is_labelled(number, lines):
        problems.append(
            (
                "INVOICE_NUMBER_LABEL",
                "The invoice number is not printed next to an invoice-number label",
            )
        )
    if _other_labelled_numbers(number, lines):
        problems.append(
            (
                "INVOICE_NUMBER_CONFLICT",
                "The document has a different number next to an invoice-number label",
            )
        )
    return problems


def _plain(number: str) -> str:
    return "".join(c for c in number.casefold() if c.isalnum())


def _is_labelled(number: str, lines: list[str]) -> bool:
    """False when every place that prints *number* lacks an invoice-number label."""
    if _NAMES_ITSELF.match(number):
        return True
    places = 0
    pattern = re.compile(rf"(?<!\w){re.escape(number)}(?!\w)", re.IGNORECASE)
    for at, line in enumerate(lines):
        for match in pattern.finditer(line):
            places += 1
            # "1001" inside "1001-2" is a part of another number.
            whole = not re.match(r"[-/.]\w", line[match.end() : match.end() + 2])
            if whole and _has_label(lines, at, match.start()):
                return True
            if places == _MAX_PLACES:
                return False
    return places == 0


def _has_label(lines: list[str], at: int, start: int) -> bool:
    # What stands between the number and the value before it on the same line
    before = re.split(r"\S*\d\S*", lines[at][:start][-200:])[-1]
    if _names_the_number(before) or _BARE_LABEL.search(before):
        return True
    under_invoice = at > 0 and bool(_BARE_LABEL.search(lines[at - 1]))
    if _NUMBER_LABEL.search(before):
        return under_invoice and bool(_NO_ALONE.fullmatch(before))
    if under_invoice:
        return True

    # Skip the values above, then look through the block of labels over them.
    above = at - 1
    stop = max(-1, at - 1 - _LINES_UP)
    while above > stop and _is_value(lines[above]):
        above -= 1
    if above > stop and lines[above].count("|") == lines[at].count("|") > 1:
        column = lines[at][:start].count("|")
        return _names_the_number(lines[above].split("|")[column])
    while above > stop and not _is_value(lines[above]):
        if _names_the_number(lines[above]):
            return True
        above -= 1
    return False


def _names_the_number(text: str) -> bool:
    return bool(_LABEL.search(text) or _CREDIT_LABEL.search(text))


def _is_value(line: str) -> bool:
    return any(c.isdigit() for c in line)


def _other_labelled_numbers(number: str, lines: list[str]) -> list[str]:
    """Numbers other than *number* right after an invoice-number label, on its line or the next."""
    found = []
    for at, line in enumerate(lines):
        after = [line[label.end() : label.end() + 100] for label in _LABEL.finditer(line)]
        ends_with_label = any(not any(c.isalnum() for c in rest) for rest in after)
        below = lines[at + 1] if at + 1 < len(lines) else ""
        # One or two characters under a label are a page number, not an invoice number.
        if len(below.split()) == 1 and len(_plain(below)) > 2:
            # The bare word alone on its line can be a label or the title of the page. Under a
            # title stand order numbers and phone numbers, so there only digits count.
            if ends_with_label or (_BARE_LABEL.match(line) and below.isdecimal()):
                after.append(below)
        for rest in after:
            match = _NUMBER.match(rest)
            if not match or _starts_with(rest, number):
                continue
            other = match[1].rstrip(".-/")
            whole = rest[match.start(1) :].split()[0].rstrip(".,;")
            if _is_value(other) and not _DATE_OR_AMOUNT.fullmatch(whole):
                found.append(other)
    return found


def _starts_with(text: str, number: str) -> bool:
    """True when the first words of *text* are *number*, which can be printed with spaces."""
    start = ""
    for word in text.split():
        start += _plain(word)
        if len(start) >= len(_plain(number)):
            break
    return start == _plain(number)
