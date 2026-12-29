"""PDF text and table extraction using PyMuPDF and pdfplumber."""

from __future__ import annotations

import io
import logging
import re
import time
from dataclasses import dataclass, field

import fitz  # PyMuPDF
import pdfplumber

from app.config import settings

logger = logging.getLogger(__name__)

# A page is a scan with some typed text on it (page number, fax header, stamp)
# when images cover at least this share of it and it has less typed text than this.
_SCAN_IMAGE_COVERAGE = 0.5
_SCAN_MAX_TYPED_CHARS = 300
_INVISIBLE_TEXT = 3  # PDF text render mode of the hidden layer OCR programs write
# Share of the parse time still left that OCR of such pages may use. The rest is for
# what follows: other attachments of an email, and a step that cannot be interrupted.
_TYPED_SCAN_TIME_SHARE = 0.5


@dataclass
class ExtractedContent:
    """Container for extracted document content."""

    text: str
    metadata: dict = field(default_factory=dict)
    page_count: int = 1
    tables: list[dict] = field(default_factory=list)


@dataclass
class TypedScans:
    """The pages of one open PDF that are scans with some typed text on them."""

    doc: fitz.Document
    page_nums: list[int]
    page_texts: list[str]
    rendered_pixels: int  # what the pages with no text already used of the render budget


def _is_scan_with_typed_text(page: fitz.Page, typed_text: str) -> bool:
    """Tell a scan that carries a typed header from a text page that carries an image."""
    if len("".join(typed_text.split())) >= _SCAN_MAX_TYPED_CHARS:
        return False
    boxes = [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
    if not boxes:
        return False
    # Image boxes ignore page rotation, so compare them with the unrotated page.
    page_box = page.rect * page.derotation_matrix
    covered = sum((box & page_box).get_area() for box in boxes if box.intersects(page_box))
    if covered < _SCAN_IMAGE_COVERAGE * page_box.get_area():
        return False
    # Hidden text means the scan was already read by an OCR program.
    return all(span["type"] != _INVISIBLE_TEXT for span in page.get_texttrace())


def _render_pixels(page: fitz.Page) -> int:
    return int(page.rect.width * (300 / 72) * page.rect.height * (300 / 72))


def _ocr_page(page: fitz.Page, timeout: float | None = None) -> str:
    """Render a page at 300 DPI and read it with OCR."""
    import numpy as np

    from app.services.image_extractor import extract_image
    from app.services.preprocessor import preprocess_image

    started = time.monotonic()
    pixmap = page.get_pixmap(dpi=300)
    img_array = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
        pixmap.height, pixmap.width, pixmap.n
    )
    preprocessed = preprocess_image(img_array)
    if timeout is None:
        return extract_image(preprocessed, engine=settings.ocr_engine).text
    left = timeout - (time.monotonic() - started)
    if left <= 0:
        raise TimeoutError("No time left for OCR")
    return extract_image(preprocessed, engine=settings.ocr_engine, timeout=left).text


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def _read_typed_scans(scans: TypedScans, stop_at: float | None) -> tuple[list[str], list[int]]:
    """Read scans that also have typed text; return their OCR text and the pages not read.

    The document can be stored without this text, so nothing here fails it: a page that
    does not fit the render budget or the time left keeps its typed text only.
    """
    rendered_pixels = scans.rendered_pixels
    ocr_texts: list[str] = []
    unread: list[int] = []
    for page_num in scans.page_nums:
        page = scans.doc[page_num]
        pixels = _render_pixels(page)
        timeout = None if stop_at is None else stop_at - time.monotonic()
        if (
            pixels > settings.parser_max_image_pixels
            or rendered_pixels + pixels > settings.parser_max_document_pixels
            or (timeout is not None and timeout <= 0)
        ):
            unread.append(page_num)
            continue
        rendered_pixels += pixels
        try:
            ocr_text = _ocr_page(page, timeout)
        except Exception:
            logger.warning("OCR of page %d failed, typed text kept", page_num + 1, exc_info=True)
            ocr_text = ""
        if not ocr_text.strip():
            # The rendered page shows its typed text, so an empty answer is a failed read.
            unread.append(page_num)
        elif not _words(ocr_text) <= _words(scans.page_texts[page_num]):
            # One new word is enough to keep it: that word can be the total.
            ocr_texts.append(f"\n--- OCR OF PAGE {page_num + 1} ---\n{ocr_text.strip()}")
    return ocr_texts, unread


def _unread_notes(page_nums: list[int]) -> list[str]:
    if not page_nums:
        return []
    pages = ", ".join(str(n + 1) for n in page_nums)
    subject = (
        f"image on page {pages} was" if len(page_nums) == 1 else f"images on pages {pages} were"
    )
    return [f"The {subject} not read, only the typed text there, so values may be missing"]


def read_typed_scans(
    pdfs: list[TypedScans], deadline: float | None
) -> list[tuple[list[str], list[str]]]:
    """Read the typed scans of some PDFs; return the OCR texts and the unread notes of each.

    All of them share one part of the time left. Each PDF has its own render budget. No
    error leaves this function: the typed text is already stored.
    """
    stop_at = None
    if deadline is not None:
        now = time.monotonic()
        stop_at = now + (deadline - now) * _TYPED_SCAN_TIME_SHARE
    results = []
    for scans in pdfs:
        try:
            ocr_texts, unread = _read_typed_scans(scans, stop_at)
        except Exception:
            logger.warning("OCR of scans with typed text failed", exc_info=True)
            ocr_texts, unread = [], scans.page_nums
        finally:
            scans.doc.close()
        results.append((ocr_texts, _unread_notes(unread)))
    return results


def extract_pdf(
    data: bytes,
    deadline: float | None = None,
    typed_scans: list[TypedScans] | None = None,
) -> ExtractedContent:
    """Extract text and tables from a PDF.

    Uses PyMuPDF for text extraction, falls back to pdfplumber for tables.
    Scanned pages (no text blocks, or a large image with only a little typed
    text on it) are rendered to images at 300 DPI for OCR. A scan with typed text
    that does not fit the render or time budget keeps its typed text and is named in
    ``metadata["unread_notes"]``; a page with no text at all fails the document.

    Args:
        data: Raw PDF bytes
        typed_scans: When given, scans with typed text are added to it and not read, for
            a caller that reads them later with ``read_typed_scans``

    Returns:
        ExtractedContent with concatenated page text and metadata

    Raises:
        ValueError: If PDF is corrupt or encrypted
    """
    from app.services.preprocessor import check_parse_deadline

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        # fitz error classes vary across PyMuPDF versions; the documented
        # contract is a ValueError for corrupt/unreadable input.
        raise ValueError(f"Corrupt or unreadable PDF: {exc}") from exc

    if doc.is_encrypted:
        doc.close()
        raise ValueError("PDF is encrypted")

    max_pages = settings.max_pages
    total_pages = min(doc.page_count, max_pages)
    has_tables = False
    page_texts: list[str] = []
    rendered_pixels = 0
    scan_pages: list[int] = []

    for page_num in range(total_pages):
        check_parse_deadline(deadline)
        page = doc[page_num]
        blocks = page.get_text("blocks")

        # Text-native page: take the text from the blocks (type 0 = text)
        page_text = "\n".join(block[4] for block in blocks if block[6] == 0)

        if not blocks:
            # Scanned page: render to image for OCR. The render budget is
            # checked before allocating the pixmap (lane B B8).
            from app.services.preprocessor import ParserBudgetError

            page_pixels = _render_pixels(page)
            rendered_pixels += page_pixels
            if (
                page_pixels > settings.parser_max_image_pixels
                or rendered_pixels > settings.parser_max_document_pixels
            ):
                raise ParserBudgetError(
                    f"PDF render budget exceeded at page {page_num + 1}: "
                    f"{page_pixels} pixels/page (max {settings.parser_max_image_pixels}), "
                    f"{rendered_pixels} total (max {settings.parser_max_document_pixels})"
                )
            page_text = _ocr_page(page)
        else:
            try:
                is_scan = _is_scan_with_typed_text(page, page_text)
            except Exception:
                logger.warning("Cannot tell if page %d is a scan", page_num + 1, exc_info=True)
                is_scan = True  # OCR it: a wasted read is better than a lost one
            if is_scan:
                scan_pages.append(page_num)

        page_texts.append(page_text)

    actual_page_count = doc.page_count

    # Extract tables via pdfplumber
    table_texts: list[str] = []
    structured_tables: list[dict] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page_num, page in enumerate(pdf.pages[:total_pages]):
                check_parse_deadline(deadline)
                raw_tables = page.extract_tables()
                if raw_tables:
                    has_tables = True
                    for table in raw_tables:
                        table_texts.append(_table_to_markdown(table))
                        structured = _table_to_structured(table, page=page_num + 1)
                        if structured:
                            structured_tables.append(structured)
    except TimeoutError:
        raise
    except Exception:
        logger.warning("pdfplumber table extraction failed", exc_info=True)

    # Last, so these pages only get the pixels and the time nothing else needed.
    scans = TypedScans(doc, scan_pages, page_texts, rendered_pixels)
    ocr_texts: list[str] = []
    unread_notes: list[str] = []
    if typed_scans is None:
        [(ocr_texts, unread_notes)] = read_typed_scans([scans], deadline)
    elif scan_pages:
        typed_scans.append(scans)
    else:
        doc.close()

    # Combine page texts with markers
    combined_parts: list[str] = []
    for i, text in enumerate(page_texts):
        if i > 0:
            combined_parts.append(f"\n---PAGE {i + 1}---\n")
        combined_parts.append(text.strip())

    # Append table content if found
    if table_texts:
        combined_parts.append("\n\n--- TABLES ---\n")
        combined_parts.extend(table_texts)

    # After all typed text: only the start of a long text reaches the model, so OCR text
    # placed earlier could push a typed total out of it.
    combined_parts.extend(ocr_texts)

    combined_text = "\n".join(combined_parts)

    return ExtractedContent(
        text=combined_text,
        metadata={
            "page_count": total_pages,
            "total_pages_in_pdf": actual_page_count,
            "has_tables": has_tables,
            "truncated": actual_page_count > max_pages,
            "unread_notes": unread_notes,
        },
        page_count=total_pages,
        tables=structured_tables,
    )


def _table_to_structured(table: list[list[str | None]], page: int = 1) -> dict | None:
    """Convert a pdfplumber table to structured dict with headers and rows.

    Returns None for empty or single-row tables.
    """
    if not table or len(table) < 2:
        return None

    headers = [str(cell) if cell is not None else "" for cell in table[0]]
    rows = [[str(cell) if cell is not None else "" for cell in row] for row in table[1:]]
    if not any(headers) and not any(any(r) for r in rows):
        return None

    return {"headers": headers, "rows": rows, "page": page}


def _table_to_markdown(table: list[list[str | None]]) -> str:
    """Convert a pdfplumber table to markdown format."""
    if not table:
        return ""

    rows: list[str] = []
    for row in table:
        cells = [str(cell) if cell is not None else "" for cell in row]
        rows.append("| " + " | ".join(cells) + " |")

        # Add header separator after first row
        if len(rows) == 1:
            rows.append("| " + " | ".join("---" for _ in cells) + " |")

    return "\n".join(rows)
