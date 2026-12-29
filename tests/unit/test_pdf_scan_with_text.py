"""A scanned page with a little typed text on it still goes to OCR (real PDFs, not mocks)."""

from __future__ import annotations

import asyncio
import io
import shutil
import time
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fitz
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.config import settings
from app.services.email_extractor import extract_eml, extract_msg_file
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


# --- a page that already has typed text never fails the document ---

SLIDE = (96, 54)  # points; 400 x 225 pixels at 300 DPI
SLIDE_PIXELS = 400 * 225


def _deck(slides: list[str | None]) -> bytes:
    """Small pages over a full-page image. A page given as None has no typed text."""
    image = _png([], size=(192, 108))
    doc = fitz.open()
    for text in slides:
        page = doc.new_page(width=SLIDE[0], height=SLIDE[1])
        page.insert_image(page.rect, stream=image, keep_proportion=False)
        if text:
            page.insert_text((8, 25), text, fontsize=9)
    return doc.tobytes()


@pytest.fixture
def clock(monkeypatch):
    """A clock that only OCR moves, so a time test does not depend on the machine."""
    now = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(time, "monotonic", lambda: now.seconds)
    return now


def _ocr_that_takes(clock, seconds: float):
    def run(*_args, **_kwargs):
        clock.seconds += seconds
        return ExtractedContent(text="TEXT FROM OCR")

    return run


def test_typed_pages_over_the_render_budget_keep_their_typed_text(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_document_pixels", int(2.5 * SLIDE_PIXELS))

    result = extract_pdf(_deck([f"Slide {i}" for i in range(1, 6)]))

    assert ocr.call_count == 2
    assert all(f"Slide {i}" in result.text for i in range(1, 6))
    [note] = result.metadata["unread_notes"]
    assert "3, 4, 5" in note


def test_typed_page_too_large_to_render_keeps_its_typed_text(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_image_pixels", SLIDE_PIXELS - 1)

    result = extract_pdf(_deck(["Slide 1"]))

    assert ocr.call_count == 0
    assert "Slide 1" in result.text
    assert len(result.metadata["unread_notes"]) == 1


def test_page_with_no_text_over_the_render_budget_still_fails(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_document_pixels", int(1.5 * SLIDE_PIXELS))

    with pytest.raises(ParserBudgetError, match="page 3"):
        extract_pdf(_deck([None, "Slide 2", None]))


def test_typed_pages_do_not_use_the_budget_of_a_page_with_no_text(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_document_pixels", int(2.5 * SLIDE_PIXELS))

    result = extract_pdf(_deck(["Slide 1", "Slide 2", None]))

    assert ocr.call_count == 2
    assert "TEXT FROM OCR" in result.text.split("---PAGE 3---")[1]
    [note] = result.metadata["unread_notes"]
    assert "page 2 " in note


def test_typed_pages_stop_going_to_ocr_while_time_is_left(ocr, clock) -> None:
    ocr.side_effect = _ocr_that_takes(clock, 30)
    deadline = clock.seconds + 120

    result = extract_pdf(_deck([f"Slide {i}" for i in range(1, 9)]), deadline=deadline)

    assert clock.seconds < deadline
    assert ocr.call_count >= 1
    assert all(f"Slide {i}" in result.text for i in range(1, 9))
    [note] = result.metadata["unread_notes"]
    assert "8" in note


def test_typed_page_gets_no_more_ocr_time_than_is_left(ocr, clock) -> None:
    ocr.side_effect = _ocr_that_takes(clock, 100)

    extract_pdf(_deck([None, "Slide 2"]), deadline=clock.seconds + 120)

    assert ocr.call_count == 2
    assert 0 < ocr.call_args.kwargs["timeout"] < 20


def test_slow_tesseract_is_stopped_and_the_typed_text_is_kept(tmp_path, monkeypatch) -> None:
    # By full name: other tests replace the top-level module.
    pytesseract = pytest.importorskip("pytesseract.pytesseract")
    slow = tmp_path / "tesseract"
    slow.write_text(
        '#!/bin/sh\ncase "$1" in --version) echo "tesseract 5.3.0";; *) exec sleep 60;; esac\n'
    )
    slow.chmod(0o755)
    monkeypatch.setattr(pytesseract, "tesseract_cmd", str(slow))
    started = time.monotonic()

    result = extract_pdf(_deck(["Slide 1"]), deadline=started + 6)

    assert time.monotonic() - started < 6
    assert "Slide 1" in result.text
    assert len(result.metadata["unread_notes"]) == 1


def test_ocr_that_fails_on_a_typed_page_does_not_fail_the_document(ocr) -> None:
    ocr.side_effect = RuntimeError("tesseract crashed")

    result = extract_pdf(_deck(["Slide 1"]))

    assert "Slide 1" in result.text
    assert len(result.metadata["unread_notes"]) == 1


def test_ocr_that_fails_on_a_page_with_no_text_still_fails(ocr) -> None:
    ocr.side_effect = RuntimeError("tesseract crashed")

    with pytest.raises(RuntimeError, match="crashed"):
        extract_pdf(_deck([None]))


def test_ocr_that_finds_nothing_on_a_typed_page_is_reported(ocr) -> None:
    """The rendered page shows the typed text, so an empty answer means OCR did not work."""
    ocr.return_value = ExtractedContent(text=" ")

    result = extract_pdf(_deck(["Slide 1"]))

    assert len(result.metadata["unread_notes"]) == 1


def test_pages_that_were_all_read_leave_no_note(ocr) -> None:
    result = extract_pdf(_deck(["Slide 1", None]))

    assert ocr.call_count == 2
    assert result.metadata["unread_notes"] == []


def test_unread_page_of_an_attached_pdf_is_reported(ocr, monkeypatch) -> None:
    monkeypatch.setattr(settings, "parser_max_document_pixels", int(1.5 * SLIDE_PIXELS))
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = "a@example.com", "b@example.com", "Deck"
    message.set_content("See the attachments")
    for slides in (["Slide 1"], ["Slide 1", "Slide 2"]):
        message.add_attachment(
            _deck(slides), maintype="application", subtype="pdf", filename="deck\x00.pdf"
        )

    result = extract_eml(message.as_bytes())

    assert result.text.count("Slide 1") == 2
    [note] = result.metadata["unread_notes"]
    assert note.startswith("Attachment 2: ")
    assert "\x00" not in note


def test_invoice_comparison_warns_about_an_unread_page(ocr, monkeypatch, tmp_path) -> None:
    from app.services import claude_extractor
    from scripts import compare_invoice_po

    async def extract(_text, _doc_type):
        return claude_extractor.ExtractionResult(data={}, confidence=0.99)

    monkeypatch.setattr(claude_extractor, "extract", extract)
    monkeypatch.setattr(settings, "parser_max_image_pixels", SLIDE_PIXELS - 1)
    path = tmp_path / "invoice.pdf"
    path.write_bytes(_deck(["Slide 1"]))

    _data, warnings = asyncio.run(compare_invoice_po._extract_pdf(path, "invoice"))

    assert len(warnings) == 1
    assert "page 1 was not read" in warnings[0]


def test_ocr_text_never_comes_before_typed_text(ocr) -> None:
    """Only the start of a long text is sent to the model, so OCR must not push typed text back."""
    pdf = _deck(["Slide 1", "Slide 2", "TOTAL DUE 49"])
    with patch("app.services.pdf_extractor._is_scan_with_typed_text", return_value=False):
        typed_only = extract_pdf(pdf).text

    result = extract_pdf(pdf)

    assert ocr.call_count == 3
    assert result.text.startswith(typed_only)
    assert result.text.count("TEXT FROM OCR") == 3
    assert "PAGE 3 ---\nTEXT FROM OCR" in result.text


def test_ocr_that_only_repeats_the_typed_text_is_left_out(ocr) -> None:
    ocr.return_value = ExtractedContent(text="slide\n1:")

    result = extract_pdf(_deck(["Slide 1"]))

    assert result.text == "Slide 1"
    assert result.metadata["unread_notes"] == []


def test_ocr_that_adds_one_number_is_kept(ocr) -> None:
    ocr.return_value = ExtractedContent(text="Slide 1 49.00")

    assert "49.00" in extract_pdf(_deck(["Slide 1"])).text


def test_page_that_cannot_be_checked_for_a_scan_does_not_fail_the_document(ocr) -> None:
    broken = RuntimeError("cannot read the image list")
    with patch("app.services.pdf_extractor._is_scan_with_typed_text", side_effect=broken):
        result = extract_pdf(_deck(["Slide 1"]))

    assert "Slide 1" in result.text
    assert "TEXT FROM OCR" in result.text  # when in doubt, the page is read


# --- several PDFs attached to one email ---


def _read_eml(pdfs: list[bytes], deadline: float | None = None) -> ExtractedContent:
    message = EmailMessage()
    message.set_content("See the attachments")
    for i, pdf in enumerate(pdfs, start=1):
        message.add_attachment(
            pdf, maintype="application", subtype="pdf", filename=f"file{i}.pdf"
        )
    return extract_eml(message.as_bytes(), deadline=deadline)


def _read_msg(pdfs: list[bytes], deadline: float | None = None) -> ExtractedContent:
    message = MagicMock(body="See the attachments", date=None)
    message.attachments = [
        MagicMock(data=pdf, longFilename=f"file{i}.pdf") for i, pdf in enumerate(pdfs, start=1)
    ]
    library = MagicMock()
    library.Message.return_value = message
    with (
        patch("app.services.email_extractor.HAS_EXTRACT_MSG", True),
        patch("app.services.email_extractor.extract_msg", library, create=True),
    ):
        return extract_msg_file(b"msg", deadline=deadline)


both_email_formats = pytest.mark.parametrize("read", [_read_eml, _read_msg])


@both_email_formats
def test_ocr_text_of_an_attachment_comes_after_every_typed_attachment(ocr, read) -> None:
    pdfs = [_deck(["Slide 1", "Slide 2"]), _deck(["TOTAL DUE 49"])]
    with patch("app.services.pdf_extractor._is_scan_with_typed_text", return_value=False):
        typed_only = read(pdfs).text

    text = read(pdfs).text

    assert ocr.call_count == 3
    assert text.startswith(typed_only)
    late = text[len(typed_only) :]
    assert late.count("TEXT FROM OCR") == 3
    assert late.index("file1.pdf") < late.index("PAGE 2") < late.index("file2.pdf")


@both_email_formats
def test_typed_scans_do_not_use_the_time_of_a_later_attachment(ocr, clock, read) -> None:
    """Without the typed scans this email needs 80 of its 120 seconds."""
    ocr.side_effect = _ocr_that_takes(clock, 20)
    deadline = clock.seconds + 120

    result = read([_deck([f"Slide {i}" for i in range(1, 7)]), _deck([None] * 4)], deadline)

    assert clock.seconds < deadline
    assert result.text.count("TEXT FROM OCR") >= 4
    [note] = result.metadata["unread_notes"]
    assert note.startswith("Attachment 1: ")


@both_email_formats
def test_typed_scans_of_all_attachments_share_one_time_limit(ocr, clock, read) -> None:
    ocr.side_effect = _ocr_that_takes(clock, 30)
    started = clock.seconds

    result = read([_deck(["A 1", "A 2"]), _deck(["B 1", "B 2"])], started + 120)

    assert clock.seconds - started == 60  # half of the 120 seconds left, for both together
    [note] = result.metadata["unread_notes"]
    assert note.startswith("Attachment 2: ")


@both_email_formats
def test_late_ocr_that_fails_never_fails_the_email(ocr, read) -> None:
    with patch("app.services.pdf_extractor._render_pixels", side_effect=RuntimeError("broken")):
        result = read([_deck(["Slide 1"]), _deck(["TOTAL DUE 49"])])

    assert "Slide 1" in result.text
    assert "TOTAL DUE 49" in result.text
    first, second = result.metadata["unread_notes"]
    assert first.startswith("Attachment 1: ")
    assert second.startswith("Attachment 2: ")
