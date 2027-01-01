"""Image OCR extraction using pytesseract (default) or PaddleOCR (opt-in)."""

from __future__ import annotations

import logging
import threading
import time
from statistics import median
from typing import Any

import numpy as np

try:
    import pytesseract
    from pytesseract import Output

    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False

try:
    from paddleocr import PaddleOCR

    HAS_PADDLE = True
except ImportError:
    HAS_PADDLE = False

from app.services.pdf_extractor import ExtractedContent
from app.services.preprocessor import (
    decode_image,
    flatten_photo,
    local_contrast,
    preprocess_image,
)

logger = logging.getLogger(__name__)

# Tesseract gives each word 0 to 100. Words below this are left out when two readings of
# one photo are compared, because noise read as letters scores low.
_SURE_WORD = 60
# The second reading of a photo is not started with fewer seconds than this left. Evening out
# the light cannot be stopped half way. It took 0.6 s for 40 megapixels, so this leaves room
# for a busy machine.
_SECOND_READING_NEEDS = 10.0
# A photo with fewer confident letters and digits than this after two readings is read a third
# time, and the third reading is kept only if it reaches this number. Any number from 24 to 38
# gave the same result on the 30 receipt photos it was set on.
_HARDLY_READ = 30
# Tesseract's page layout that looks for words anywhere, not for blocks of text.
_WORDS_ANYWHERE = "--psm 11"
_HARD_TO_READ = "the photo was hard to read, so its text may be wrong or incomplete"

# Lazy-initialized PaddleOCR instance (heavy model load). The lock keeps the
# singleton init race-free: DX3 moved extract_image into asyncio.to_thread, so
# concurrent paddle jobs reach _get_paddle_ocr() on worker threads at once.
_paddle_instance: PaddleOCR | None = None
_paddle_lock = threading.Lock()


def _get_paddle_ocr() -> PaddleOCR:
    """Get or create PaddleOCR instance (singleton)."""
    global _paddle_instance
    with _paddle_lock:
        if _paddle_instance is None:
            _paddle_instance = PaddleOCR(use_angle_cls=True, lang="en")
    return _paddle_instance


def extract_photo(
    image_bytes: bytes,
    engine: str = "tesseract",
    max_pixels: int | None = None,
    deadline: float | None = None,
) -> ExtractedContent:
    """Extract text from the bytes of an uploaded picture.

    A picture with uneven light is read a second time, see read_photo_again.
    """
    first = read_photo(image_bytes, engine=engine, max_pixels=max_pixels)
    return read_photo_again(first, image_bytes, max_pixels=max_pixels, deadline=deadline)


def read_photo(
    image_bytes: bytes, engine: str = "tesseract", max_pixels: int | None = None
) -> ExtractedContent:
    """Read the bytes of a picture once."""
    return extract_image(preprocess_image(decode_image(image_bytes, max_pixels)), engine=engine)


def read_photo_again(
    first: ExtractedContent,
    image_bytes: bytes,
    max_pixels: int | None = None,
    deadline: float | None = None,
) -> ExtractedContent:
    """Read a picture with uneven light again with the light evened out.

    Returns the reading with more letters and digits in confident words. If that is still
    hardly any, the picture is read a third time, see _read_hard_photo. *first* is already a
    result, so no error leaves this function, and it stops one second before *deadline*
    (time.monotonic).
    """
    if first.metadata["engine"] != "tesseract":
        return first
    if deadline is not None and deadline - time.monotonic() < _SECOND_READING_NEEDS:
        return first
    best = first
    try:
        flat = flatten_photo(decode_image(image_bytes, max_pixels))
        if flat is None:
            return first
        for read in (_read_flat_photo, _read_hard_photo):
            left = 0.0 if deadline is None else deadline - time.monotonic() - 1
            if deadline is not None and left <= 0:
                break
            reading = read(flat, left)
            # A picture without print gives a few stray letters to a search for single words.
            if read is _read_flat_photo or _sure_letters(reading) >= _HARDLY_READ:
                best = max(best, reading, key=_sure_letters)
            if _sure_letters(best) >= _HARDLY_READ:
                break
    except Exception:
        logger.warning("Reading the photo again failed, keeping what was read", exc_info=True)
    return best


def _sure_letters(reading: ExtractedContent) -> int:
    return int(reading.metadata.get("sure_letters", 0))


def _read_flat_photo(flat: np.ndarray, timeout: float) -> ExtractedContent:
    return extract_image(flat, engine="tesseract", timeout=timeout)


def _read_hard_photo(flat: np.ndarray, timeout: float) -> ExtractedContent:
    """Read a photo in which almost no text was found.

    Two things hide all the print at once. Print lighter than the one brightness at which
    Tesseract splits ink from paper is erased, which local contrast prevents. A patterned
    background is taken for blocks of text, so this reading looks for single words instead.
    Words found this way are less reliable, so the note sends the record to review.
    """
    reading = extract_image(
        local_contrast(flat), engine="tesseract", timeout=timeout, config=_WORDS_ANYWHERE
    )
    reading.metadata["unread_notes"] = [_HARD_TO_READ]
    return reading


def extract_image(
    image: np.ndarray, engine: str = "tesseract", timeout: float = 0, config: str = ""
) -> ExtractedContent:
    """Extract text from a preprocessed image using OCR.

    Args:
        image: Preprocessed grayscale numpy array
        engine: OCR engine — "tesseract" (default) or "paddle"
        timeout: Seconds after which Tesseract is stopped; 0 means no limit.
            PaddleOCR runs in this process and cannot be stopped.
        config: Extra options for Tesseract

    Returns:
        ExtractedContent with extracted text and engine metadata

    Raises:
        RuntimeError: If the requested engine is not installed
        TimeoutError: If Tesseract did not finish within *timeout*
    """
    sure_letters = None
    if engine == "paddle" and HAS_PADDLE:
        text = _extract_with_paddle(image)
    elif engine == "paddle" and not HAS_PADDLE:
        logger.warning("PaddleOCR not installed, falling back to tesseract")
        text, sure_letters = _extract_with_tesseract(image, timeout, config)
    elif HAS_TESSERACT:
        text, sure_letters = _extract_with_tesseract(image, timeout, config)
    else:
        raise RuntimeError("No OCR engine available. Install pytesseract or paddleocr.")

    actual_engine = engine if (engine == "paddle" and HAS_PADDLE) else "tesseract"

    metadata: dict[str, Any] = {"engine": actual_engine}
    if sure_letters is not None:
        metadata["sure_letters"] = sure_letters
    return ExtractedContent(
        text=text,
        metadata=metadata,
        page_count=1,
    )


def _extract_with_tesseract(
    image: np.ndarray, timeout: float = 0, config: str = ""
) -> tuple[str, int]:
    """Text with one printed line per line, and its letters and digits in confident words."""
    try:
        data = pytesseract.image_to_data(
            image, config=config, output_type=Output.DICT, timeout=timeout
        )
    except OSError:
        # Catches TesseractNotFoundError (subclass of EnvironmentError/OSError),
        # FileNotFoundError, and other OS-level failures
        logger.warning("Tesseract unavailable, returning empty text")
        return "", 0
    except RuntimeError as exc:
        # pytesseract has no exception type of its own for a timeout.
        if timeout and "timeout" in str(exc):
            raise TimeoutError(f"Tesseract did not finish in {timeout:.1f}s") from exc
        raise

    sure_letters = sum(
        sum(c.isalnum() for c in text)
        for text, confidence in zip(data["text"], data["conf"], strict=True)
        if float(confidence) >= _SURE_WORD
    )
    return "\n".join(" ".join(line) for line in _printed_lines(data)), sure_letters


def _printed_lines(data: dict[str, list[Any]]) -> list[list[str]]:
    """Words of each printed line from left to right, lines from top to bottom.

    Tesseract already knows which words share a line, so its lines are kept whole. The top
    edge of a word is no guide: a "t" or a comma moves it. Tesseract splits a wide gap, such
    as the one before a price, into two lines. Those are joined when their middles are level.
    """
    found: dict[tuple[int, ...], list[int]] = {}
    for i, text in enumerate(data["text"]):
        if text.strip():
            line = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            found.setdefault(line, []).append(i)

    # Medians, so that one mark read as a very tall word does not move its line.
    parts = []
    for words in found.values():
        height = median(data["height"][i] for i in words)
        middle = median(data["top"][i] + data["height"][i] / 2 for i in words)
        parts.append((middle, height, words))
    parts.sort(key=lambda part: part[0])

    rows: list[tuple[float, float, list[int]]] = []
    for middle, height, words in parts:
        if rows and middle - rows[-1][0] < min(height, rows[-1][1]) / 2:
            rows[-1][2].extend(words)
        else:
            rows.append((middle, height, words))
    return [
        [data["text"][i].strip() for i in sorted(words, key=lambda i: data["left"][i])]
        for _, _, words in rows
    ]


def _extract_with_paddle(image: np.ndarray) -> str:
    """Extract text using PaddleOCR with spatial reading-order reconstruction."""
    ocr = _get_paddle_ocr()
    results = ocr.ocr(image, cls=True)

    if not results or not results[0]:
        return ""

    # Each result entry: [bbox_coords, (text, confidence)]
    entries: list[tuple[float, float, str]] = []
    for line in results[0]:
        bbox = line[0]
        text = line[1][0]
        # Use top-left corner for ordering
        top = bbox[0][1]
        left = bbox[0][0]
        entries.append((top, left, text))

    # Sort top-to-bottom, then left-to-right
    entries.sort(key=lambda e: (e[0], e[1]))

    return "\n".join(entry[2] for entry in entries)
