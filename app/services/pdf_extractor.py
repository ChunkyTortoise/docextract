"""PDF text and table extraction using PyMuPDF and pdfplumber."""

from __future__ import annotations

import io
import logging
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


@dataclass
class ExtractedContent:
    """Container for extracted document content."""

    text: str
    metadata: dict = field(default_factory=dict)
    page_count: int = 1
    tables: list[dict] = field(default_factory=list)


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


def extract_pdf(data: bytes, deadline: float | None = None) -> ExtractedContent:
    """Extract text and tables from a PDF.

    Uses PyMuPDF for text extraction, falls back to pdfplumber for tables.
    Scanned pages (no text blocks, or a large image with only a little typed
    text on it) are rendered to images at 300 DPI for OCR.

    Args:
        data: Raw PDF bytes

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

    for page_num in range(total_pages):
        check_parse_deadline(deadline)
        page = doc[page_num]
        blocks = page.get_text("blocks")

        # Text-native page: take the text from the blocks (type 0 = text)
        page_text = "\n".join(block[4] for block in blocks if block[6] == 0)

        if not blocks or _is_scan_with_typed_text(page, page_text):
            # Scanned page — render to image for OCR. The render budget is
            # checked before allocating the pixmap (lane B B8).
            from app.services.image_extractor import extract_image
            from app.services.preprocessor import ParserBudgetError, preprocess_image

            rect = page.rect
            page_pixels = int(rect.width * (300 / 72) * rect.height * (300 / 72))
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

            pixmap = page.get_pixmap(dpi=300)
            import numpy as np

            img_array = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
                pixmap.height, pixmap.width, pixmap.n
            )
            preprocessed = preprocess_image(img_array)
            result = extract_image(preprocessed, engine=settings.ocr_engine)
            # Typed text stays in full, so a header can appear twice.
            page_text = "\n".join(part for part in (page_text, result.text) if part)

        page_texts.append(page_text)

    actual_page_count = doc.page_count
    doc.close()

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

    combined_text = "\n".join(combined_parts)

    return ExtractedContent(
        text=combined_text,
        metadata={
            "page_count": total_pages,
            "total_pages_in_pdf": actual_page_count,
            "has_tables": has_tables,
            "truncated": actual_page_count > max_pages,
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
