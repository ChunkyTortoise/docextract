"""Email extraction for .eml and .msg files."""

from __future__ import annotations

import email
import email.policy
import logging
from email.message import EmailMessage
from html.parser import HTMLParser
from io import StringIO
from typing import NamedTuple, cast

from app.config import settings
from app.services.pdf_extractor import ExtractedContent, TypedScans
from app.services.preprocessor import ParserBudgetError, check_parse_deadline

try:
    import extract_msg

    HAS_EXTRACT_MSG = True
except ImportError:
    HAS_EXTRACT_MSG = False

logger = logging.getLogger(__name__)

# MIME types for recursive attachment processing
_PDF_MIME = "application/pdf"
_IMAGE_MIMES = {"image/jpeg", "image/png", "image/tiff", "image/bmp", "image/gif", "image/webp"}


class _Photo(NamedTuple):
    """An attached picture that was read once."""

    first: ExtractedContent
    payload: bytes


class _HTMLStripper(HTMLParser):
    """Simple HTML tag stripper."""

    def __init__(self) -> None:
        super().__init__()
        self._text = StringIO()
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._text.write(data)

    def get_text(self) -> str:
        return self._text.getvalue().strip()


def strip_html(html: str) -> str:
    """Strip HTML tags and return plain text."""
    stripper = _HTMLStripper()
    stripper.feed(html)
    return stripper.get_text()


def extract_eml(data: bytes, deadline: float | None = None) -> ExtractedContent:
    """Extract content from an EML file.

    Parses headers, body (prefers text/plain, falls back to text/html with
    tag stripping), and recursively processes PDF/image attachments.

    Args:
        data: Raw EML bytes

    Returns:
        ExtractedContent with email body, attachment text, and metadata
    """
    msg = cast(EmailMessage, email.message_from_bytes(data, policy=email.policy.default))

    # Extract headers
    from_addr = str(msg.get("From", ""))
    to_addr = str(msg.get("To", ""))
    cc_addr = str(msg.get("CC", ""))
    subject = str(msg.get("Subject", ""))
    date_str = str(msg.get("Date", ""))

    # Extract body
    body = ""
    body_part = msg.get_body(preferencelist=("plain", "html"))
    if body_part is not None:
        content = body_part.get_content()
        content_type = body_part.get_content_type()
        if content_type == "text/html":
            body = strip_html(content)
        else:
            body = (
                content if isinstance(content, str) else content.decode("utf-8", errors="replace")
            )

    # Process attachments under a shared decoded-resource budget (lane B B8):
    # attachment-heavy inputs must fail within explicit budgets.
    attachment_texts: list[tuple[str, str]] = []
    photos: list[tuple[int, int, _Photo]] = []
    typed_scans: list[tuple[int, str, TypedScans]] = []
    attachment_count = 0
    budget_used = 0
    for part in msg.walk():
        check_parse_deadline(deadline)
        content_disp = part.get_content_disposition()
        if content_disp != "attachment":
            continue

        attachment_count += 1
        filename = part.get_filename() or f"attachment_{attachment_count}"
        mime = part.get_content_type()
        payload = part.get_payload(decode=True)

        if payload is None:
            continue

        budget_used += len(payload)
        if len(payload) > settings.parser_max_attachment_bytes:
            raise ParserBudgetError(
                f"Attachment {filename} exceeds per-attachment decoded budget "
                f"({len(payload)} > {settings.parser_max_attachment_bytes} bytes)"
            )
        if budget_used > settings.parser_attachment_budget_bytes:
            raise ParserBudgetError(
                f"Email attachment decoded-resource budget exceeded at {filename} "
                f"({budget_used} > {settings.parser_attachment_budget_bytes} bytes)"
            )

        scans: list[TypedScans] = []
        pictures: list[_Photo] = []
        extracted = _process_attachment(
            payload,
            mime,
            filename,
            _depth=0,
            deadline=deadline,
            typed_scans=scans,
            photos=pictures,
        )
        typed_scans.extend((attachment_count, filename, scan) for scan in scans)
        photos.extend((attachment_count, len(attachment_texts), photo) for photo in pictures)
        attachment_texts.append((filename, extracted or ""))

    # Combine
    parts = [body]
    ocr_texts, unread_notes = _read_attached_typed_scans(typed_scans, deadline)
    unread_notes += _read_attached_photos_again(attachment_texts, photos, deadline)
    parts.extend(f"\n--- ATTACHMENT: {name} ---\n{text}" for name, text in attachment_texts if text)
    parts.extend(ocr_texts)
    full_text = "\n".join(parts)

    return ExtractedContent(
        text=full_text,
        metadata={
            "from": from_addr,
            "to": to_addr,
            "cc": cc_addr,
            "subject": subject,
            "date": date_str,
            "attachment_count": attachment_count,
            "unread_notes": unread_notes,
        },
        page_count=1,
    )


def extract_msg_file(data: bytes, deadline: float | None = None) -> ExtractedContent:
    """Extract content from an Outlook .msg file.

    Args:
        data: Raw MSG bytes

    Returns:
        ExtractedContent with email body, attachment text, and metadata

    Raises:
        RuntimeError: If extract-msg is not installed
    """
    if not HAS_EXTRACT_MSG:
        raise RuntimeError("extract-msg library is required for .msg files")

    import os
    import tempfile

    # extract_msg needs a file path
    with tempfile.NamedTemporaryFile(suffix=".msg", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        msg = extract_msg.Message(tmp_path)

        sender = msg.sender or ""
        to = msg.to or ""
        cc = msg.cc or ""
        subject_val = msg.subject or ""
        date_val = str(msg.date) if msg.date else ""
        body = msg.body or ""

        # Process attachments
        attachment_texts: list[tuple[str, str]] = []
        photos: list[tuple[int, int, _Photo]] = []
        typed_scans: list[tuple[int, str, TypedScans]] = []
        attachment_count = len(msg.attachments) if msg.attachments else 0

        budget_used = 0
        if msg.attachments:
            number = 0
            for att in msg.attachments:
                number += 1
                check_parse_deadline(deadline)
                att_data = att.data
                att_name = att.longFilename or att.shortFilename or "attachment"
                mime = _guess_mime_from_filename(att_name)
                if att_data and mime:
                    budget_used += len(att_data)
                    if (
                        len(att_data) > settings.parser_max_attachment_bytes
                        or budget_used > settings.parser_attachment_budget_bytes
                    ):
                        raise ParserBudgetError(
                            f"Email attachment decoded-resource budget exceeded at {att_name}"
                        )
                    scans: list[TypedScans] = []
                    pictures: list[_Photo] = []
                    extracted = _process_attachment(
                        att_data,
                        mime,
                        att_name,
                        _depth=0,
                        deadline=deadline,
                        typed_scans=scans,
                        photos=pictures,
                    )
                    typed_scans.extend((number, str(att_name), scan) for scan in scans)
                    photos.extend((number, len(attachment_texts), photo) for photo in pictures)
                    attachment_texts.append((str(att_name), extracted or ""))

        msg.close()
    finally:
        os.unlink(tmp_path)

    parts = [body]
    ocr_texts, unread_notes = _read_attached_typed_scans(typed_scans, deadline)
    unread_notes += _read_attached_photos_again(attachment_texts, photos, deadline)
    parts.extend(f"\n--- ATTACHMENT: {name} ---\n{text}" for name, text in attachment_texts if text)
    parts.extend(ocr_texts)
    full_text = "\n".join(parts)

    return ExtractedContent(
        text=full_text,
        metadata={
            "from": sender,
            "to": to,
            "cc": cc,
            "subject": subject_val,
            "date": date_val,
            "attachment_count": attachment_count,
            "unread_notes": unread_notes,
        },
        page_count=1,
    )


def _read_attached_typed_scans(
    typed_scans: list[tuple[int, str, TypedScans]], deadline: float | None
) -> tuple[list[str], list[str]]:
    """Read the typed scans of every attached PDF; return their OCR texts and unread notes.

    Call it after all attachments are parsed and add the texts last, so this OCR takes
    neither the time nor the place of a later attachment.
    """
    from app.services.pdf_extractor import read_typed_scans

    texts: list[str] = []
    notes: list[str] = []
    results = read_typed_scans([scans for _, _, scans in typed_scans], deadline)
    for (number, filename, _), (ocr_texts, unread) in zip(typed_scans, results, strict=True):
        if ocr_texts:
            texts.append(f"\n--- ATTACHMENT: {filename} ---" + "".join(ocr_texts))
        notes.extend(f"Attachment {number}: {note}" for note in unread)
    return texts, notes


def _read_attached_photos_again(
    attachment_texts: list[tuple[str, str]],
    photos: list[tuple[int, int, _Photo]],
    deadline: float | None,
) -> list[str]:
    """Put the better reading of each photo with uneven light in its place in the texts.

    Returns a note for each photo that was hard to read.

    Call it after everything else is read, so this optional OCR takes no time from the rest.
    """
    from app.services.image_extractor import read_photo_again

    notes: list[str] = []
    for number, place, photo in photos:
        better = read_photo_again(
            photo.first,
            photo.payload,
            max_pixels=settings.parser_max_image_pixels,
            deadline=deadline,
        )
        attachment_texts[place] = (attachment_texts[place][0], better.text)
        notes.extend(
            f"Attachment {number}: {note}" for note in better.metadata.get("unread_notes", [])
        )
    return notes


def _process_attachment(
    payload: bytes,
    mime: str,
    filename: str,
    _depth: int = 0,
    deadline: float | None = None,
    typed_scans: list[TypedScans] | None = None,
    photos: list[_Photo] | None = None,
) -> str | None:
    """Recursively process a PDF or image attachment.

    Scans with typed text in a PDF are added to *typed_scans*, and pictures to *photos*, to
    be read (again) later.
    """
    if _depth >= 3:
        logger.warning("Max email attachment depth (3) reached, skipping deeper attachments")
        return ""

    try:
        if mime == _PDF_MIME:
            from app.services.pdf_extractor import extract_pdf

            result = extract_pdf(payload, deadline=deadline, typed_scans=typed_scans)
            return result.text
        elif mime in _IMAGE_MIMES:
            from app.config import settings
            from app.services.image_extractor import read_photo

            result = read_photo(
                payload,
                engine=settings.ocr_engine,
                max_pixels=settings.parser_max_image_pixels,
            )
            if photos is not None:
                photos.append(_Photo(result, payload))
            return result.text
    except (ParserBudgetError, TimeoutError):
        raise
    except Exception:
        logger.warning("Failed to process attachment: %s", filename, exc_info=True)
    return None


def _guess_mime_from_filename(filename: str) -> str | None:
    """Guess MIME type from file extension."""
    from pathlib import Path

    from app.utils.mime import ALLOWED_MIME_TYPES

    ext = Path(filename).suffix.lower()
    return ALLOWED_MIME_TYPES.get(ext)
