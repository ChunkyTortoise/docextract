"""A scanned page with a little typed text on it still goes to OCR (real PDFs, not mocks)."""

from __future__ import annotations

import io
import shutil
from unittest.mock import patch

import fitz
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.config import settings
from app.services.pdf_extractor import ExtractedContent, extract_pdf
from app.services.preprocessor import ParserBudgetError

INVOICE_LINES = ["INVOICE INV-7731", "Vendor Harbor Supply", "Widget 2 x 24.50", "Total 49.00"]


def _png(lines: list[str], size: tuple[int, int] = (1700, 2200)) -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=70)
    for i, line in enumerate(lines):
        draw.text((150, 300 + i * 200), line, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _pdf(
    *,
    image: bytes | None = None,
    image_rects: list[tuple[float, float, float, float]] | None = None,
    text: str = "",
    invisible: bool = False,
    rotation: int = 0,
    pages: int = 1,
) -> bytes:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=612, height=792)
        for rect in image_rects or ([(0, 0, 612, 792)] if image else []):
            page.insert_image(fitz.Rect(rect), stream=image, keep_proportion=False)
        for i, line in enumerate(text.splitlines()):
            page.insert_text((50, 30 + i * 14), line, fontsize=9, render_mode=3 if invisible else 0)
        page.set_rotation(rotation)
    return doc.tobytes()


@pytest.fixture
def ocr():
    """Replace the OCR engine and count its calls."""
    with patch(
        "app.services.image_extractor.extract_image",
        return_value=ExtractedContent(text="TEXT FROM OCR"),
    ) as fake:
        yield fake


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="needs the tesseract program")
def test_scanned_invoice_with_a_typed_page_number_is_read() -> None:
    result = extract_pdf(_pdf(image=_png(INVOICE_LINES), text="Page 1 of 1"))

    assert "INV-7731" in result.text
    assert "49.00" in result.text
    assert "Page 1 of 1" in result.text


def test_typed_text_is_kept_beside_the_ocr_text(ocr) -> None:
    result = extract_pdf(_pdf(image=_png([]), text="Received 2026-01-05\nPage 1 of 1"))

    assert ocr.call_count == 1
    assert result.text.index("Received 2026-01-05") < result.text.index("TEXT FROM OCR")


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_scan_with_a_page_number_goes_to_ocr(ocr, rotation: int) -> None:
    extract_pdf(_pdf(image=_png([]), text="Page 1 of 1", rotation=rotation))

    assert ocr.call_count == 1


def test_scan_stored_in_strips_goes_to_ocr(ocr) -> None:
    strips = [(0, y, 612, y + 99) for y in range(0, 792, 99)]
    extract_pdf(_pdf(image=_png([]), image_rects=strips, text="Page 1 of 1"))

    assert ocr.call_count == 1


def test_text_page_with_a_logo_does_not_go_to_ocr(ocr) -> None:
    text = "\n".join(f"{i} Widget model {i} quantity 2 price 24.50 amount 49.00" for i in range(30))
    result = extract_pdf(_pdf(image=_png(["LOGO"]), image_rects=[(450, 20, 590, 90)], text=text))

    assert ocr.call_count == 0
    assert "29 Widget model 29" in result.text


def test_short_text_page_with_a_logo_does_not_go_to_ocr(ocr) -> None:
    logo = [(450, 20, 590, 90)]
    extract_pdf(_pdf(image=_png(["LOGO"]), image_rects=logo, text="Receipt 12\nTotal 5.00"))

    assert ocr.call_count == 0


def test_full_page_background_behind_a_typed_page_does_not_go_to_ocr(ocr) -> None:
    text = "\n".join(f"{i} Widget model {i} quantity 2 price 24.50 amount 49.00" for i in range(30))
    extract_pdf(_pdf(image=_png([]), text=text))

    assert ocr.call_count == 0


def test_scan_that_already_has_a_hidden_text_layer_is_not_read_twice(ocr) -> None:
    text = "\n".join(INVOICE_LINES)
    result = extract_pdf(_pdf(image=_png(INVOICE_LINES), text=text, invisible=True))

    assert ocr.call_count == 0
    assert "Total 49.00" in result.text


def test_image_far_outside_the_page_does_not_count(ocr) -> None:
    extract_pdf(
        _pdf(image=_png([]), image_rects=[(600, 0, 1800, 792)], text="Receipt 12\nTotal 5.00")
    )

    assert ocr.call_count == 0


def test_scan_with_a_header_counts_against_the_render_budget(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_document_pixels", 10_000_000)

    with pytest.raises(ParserBudgetError):
        extract_pdf(_pdf(image=_png([]), text="Page 1 of 2", pages=2))
