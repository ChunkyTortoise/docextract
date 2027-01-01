"""Text read from photos by the real Tesseract, on pages drawn here."""

import asyncio
import shutil

import cv2
import numpy as np
import pytest

from app.services.ingestion import ingest
from app.services.pdf_extractor import ExtractedContent

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="needs tesseract")

ROWS = [
    ("Vendor Harbor Supply", ""),
    ("Widget A 2 x", "12.00"),
    ("Paper cups", "17,500"),
    ("Green tea, large", "26,000"),
    ("Subtotal", "43,500"),
    ("Total", "47,850"),
]


def draw(paper: int = 255, ink: int = 0) -> np.ndarray:
    page = np.full((900, 700), paper, np.uint8)
    for n, (name, amount) in enumerate(ROWS):
        y = 200 + 90 * n
        cv2.putText(page, name, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, ink, 2, cv2.LINE_AA)
        cv2.putText(page, amount, (500, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, ink, 2, cv2.LINE_AA)
    return page


def read(page: np.ndarray) -> str:
    png = cv2.imencode(".png", page)[1].tobytes()
    return asyncio.run(ingest(png, "image/png", "photo.png")).text


@needs_tesseract
def test_words_of_a_line_keep_their_printed_order():
    lines = read(draw()).splitlines()
    assert "Vendor Harbor Supply" in lines
    assert "Widget A 2 x 12.00" in lines


@needs_tesseract
@pytest.mark.parametrize("seed", range(6))
def test_shadowed_photo_on_a_dark_table_is_read(seed):
    """Faint print, a hard shadow over half the paper, camera noise and a dark table."""
    # Ink 110 reads in full for 40 of 40 noise patterns. Fainter ink, such as 135, is at the
    # limit of Tesseract and now and then gets a stray space.
    page = draw(paper=200, ink=110).astype(np.float32)
    across, down = np.meshgrid(np.arange(700), np.arange(900))
    page[across + down > 900] *= 0.45
    table = np.full((1100, 1000), 12, np.float32)
    table[100:1000, 150:850] = page
    noise = np.random.default_rng(seed).normal(0, 4, table.shape)
    text = read(np.clip(table + noise, 0, 255).astype(np.uint8))
    for _, amount in ROWS[1:]:
        assert amount in text


def faint_photo(seed: int, rows: bool = True) -> np.ndarray:
    """Print lighter than the dark clutter around the paper, on a table with camera noise."""
    random = np.random.default_rng(seed)
    photo = np.full((1300, 900), 150, np.float32)
    for _ in range(500):
        x = int(random.integers(0, 900))
        y = int(random.choice([random.integers(0, 230), random.integers(1070, 1300)]))
        size, shade = int(random.integers(6, 16)), float(random.integers(30, 70))
        cv2.circle(photo, (x, y), size, shade, -1)
    photo[250:1050, 100:800] = draw(paper=205, ink=155 if rows else 205)[50:850]
    photo += random.normal(0, 3, photo.shape)
    return np.clip(photo, 0, 255).astype(np.uint8)


def read_all(page: np.ndarray) -> ExtractedContent:
    png = cv2.imencode(".png", page)[1].tobytes()
    return asyncio.run(ingest(png, "image/png", "photo.png"))


@needs_tesseract
@pytest.mark.parametrize("seed", range(4))
def test_print_lighter_than_the_things_around_the_paper_is_read(seed):
    """One cut-off for the whole picture counts such print as paper, and all of it is lost."""
    result = read_all(faint_photo(seed))
    found = [word for word in ("Harbor", "Widget", "cups", "Subtotal") if word in result.text]
    assert len(found) >= 3, result.text
    # The reading is less reliable than the others, so a person has to check it.
    assert result.metadata["unread_notes"]


@needs_tesseract
@pytest.mark.parametrize("seed", range(4))
def test_picture_without_print_gives_no_sure_text_and_no_note(seed):
    result = read_all(faint_photo(seed, rows=False))
    assert result.metadata["sure_letters"] < 10 or result.metadata.get("unread_notes")
    assert "unread_notes" not in result.metadata
