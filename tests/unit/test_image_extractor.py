"""Tests for image extractor with mocked OCR engines."""
import sys
import time
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import pytest

from app.services.pdf_extractor import ExtractedContent

# Create a mock pytesseract module so the image_extractor can import it
_mock_pytesseract = MagicMock()
_mock_pytesseract.Output = MagicMock()
_mock_pytesseract.Output.DICT = "dict"


@pytest.fixture(autouse=True)
def _inject_pytesseract():
    """Inject mock pytesseract and force fresh image_extractor import for each test."""
    import app.services as _svc_pkg

    sys.modules["pytesseract"] = _mock_pytesseract
    # Remove module from sys.modules AND from the package namespace so that
    # both `from app.services import image_extractor` and
    # `from app.services.image_extractor import extract_image` resolve to the
    # same newly-imported module object.
    sys.modules.pop("app.services.image_extractor", None)
    _svc_pkg.__dict__.pop("image_extractor", None)
    # Reset mock call state between tests
    _mock_pytesseract.reset_mock()
    _mock_pytesseract.image_to_data.side_effect = None
    yield
    # Clean up: remove mock pytesseract and the freshly-imported module
    if sys.modules.get("pytesseract") is _mock_pytesseract:
        del sys.modules["pytesseract"]
    sys.modules.pop("app.services.image_extractor", None)
    _svc_pkg.__dict__.pop("image_extractor", None)


def _reply(words: list[tuple[str, int, int, int, int]]) -> dict:
    """What image_to_data returns, from (text, line, left, top, height)."""
    text, line, left, top, height = (list(column) for column in zip(*words, strict=True))
    ones = [1] * len(words)
    return {
        "text": text,
        "block_num": ones,
        "par_num": ones,
        "line_num": line,
        "left": left,
        "top": top,
        "height": height,
        "conf": [90] * len(words),
    }


def test_extract_image_tesseract() -> None:
    """Tesseract extraction returns ExtractedContent."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.return_value = _reply(
        [
            ("Hello", 1, 10, 10, 12),
            ("World", 1, 60, 10, 12),
            ("", 1, 110, 10, 12),
            ("Second", 2, 10, 30, 12),
            ("Line", 2, 60, 30, 12),
        ]
    )

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    assert isinstance(result, ExtractedContent)
    assert "Hello" in result.text
    assert "World" in result.text
    assert result.metadata["engine"] == "tesseract"


def test_extract_image_reading_order() -> None:
    """Words are sorted top-to-bottom, left-to-right."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.return_value = _reply(
        [
            ("bottom", 2, 10, 50, 12),
            ("top-right", 1, 60, 10, 12),
            ("top-left", 1, 10, 10, 12),
        ]
    )

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    lines = result.text.strip().split("\n")
    assert "top-left" in lines[0]
    assert "top-right" in lines[0]
    assert "bottom" in lines[1]


def test_words_of_one_line_ignore_their_top_edges() -> None:
    """A tall letter or a low comma moves the top edge of a word, not its place in the line."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.return_value = _reply(
        [
            ("Vendor", 1, 10, 14, 26),
            ("Harbor", 1, 120, 12, 28),
            ("Supply", 1, 230, 10, 36),
            ("a", 2, 10, 82, 14),
            ("Total", 2, 40, 70, 26),
        ]
    )

    result = extract_image(np.zeros((100, 200), dtype=np.uint8), engine="tesseract")

    assert result.text == "Vendor Harbor Supply\na Total"


def test_price_in_its_own_block_joins_the_line_of_its_item() -> None:
    """Tesseract puts a far column in a block of its own."""
    from app.services.image_extractor import extract_image

    reply = _reply(
        [
            ("Tea", 1, 10, 10, 30),
            ("Cake", 2, 10, 50, 30),
            ("26,000", 1, 400, 14, 32),
            ("17,500", 2, 400, 54, 32),
        ]
    )
    reply["block_num"] = [1, 1, 2, 2]
    _mock_pytesseract.image_to_data.return_value = reply

    result = extract_image(np.zeros((100, 200), dtype=np.uint8), engine="tesseract")

    assert result.text == "Tea 26,000\nCake 17,500"


def _shadowed_photo() -> bytes:
    page = np.full((200, 200), 220, np.uint8)
    page[:, 100:] = 90
    return cv2.imencode(".png", page)[1].tobytes()


def test_photo_keeps_the_reading_with_more_confident_words() -> None:
    from app.services.image_extractor import extract_photo

    weak = _reply([("T0", 1, 10, 10, 12), ("~noise~noise~", 1, 60, 10, 12)])
    weak["conf"] = [90, 12]
    good = _reply([("Total", 1, 10, 10, 12), ("43,500", 1, 60, 10, 12)])

    for replies in ([weak, good, weak], [good, weak, weak]):
        _mock_pytesseract.image_to_data.side_effect = replies
        assert extract_photo(_shadowed_photo()).text == "Total 43,500"


def test_photo_keeps_the_first_reading_when_time_runs_out() -> None:
    from app.services.image_extractor import extract_photo

    reply = _reply([("Total", 1, 10, 10, 12)])
    _mock_pytesseract.image_to_data.side_effect = [
        reply,
        RuntimeError("Tesseract process timeout"),
    ]
    assert extract_photo(_shadowed_photo(), deadline=time.monotonic() + 60).text == "Total"

    # With no time left the second reading is not started.
    _mock_pytesseract.image_to_data.side_effect = [reply]
    assert extract_photo(_shadowed_photo(), deadline=time.monotonic()).text == "Total"

    # With little time left neither the light is evened out nor the photo read again.
    _mock_pytesseract.image_to_data.side_effect = [reply]
    with patch("app.services.image_extractor.flatten_photo") as flatten:
        assert extract_photo(_shadowed_photo(), deadline=time.monotonic() + 5).text == "Total"
    flatten.assert_not_called()


def test_no_limit_is_never_passed_when_the_time_ran_out_while_the_light_was_evened_out() -> None:
    """Tesseract takes a timeout of 0 as no limit."""
    from app.services.image_extractor import extract_photo

    _mock_pytesseract.image_to_data.side_effect = [_reply([("Total", 1, 10, 10, 12)])]
    clock = iter([100.0, 119.0])
    with patch("app.services.image_extractor.time.monotonic", side_effect=lambda: next(clock)):
        assert extract_photo(_shadowed_photo(), deadline=120.0).text == "Total"


@pytest.mark.parametrize("error", [cv2.error("bad"), MemoryError(), ValueError("bad")])
def test_an_error_while_the_light_is_evened_out_keeps_the_first_reading(error) -> None:
    from app.services.image_extractor import extract_photo

    _mock_pytesseract.image_to_data.side_effect = [_reply([("Total", 1, 10, 10, 12)])]
    with patch("app.services.image_extractor.flatten_photo", side_effect=error):
        assert extract_photo(_shadowed_photo()).text == "Total"


_LONG = _reply([("Subtotal", 1, 10, 10, 12), ("Groceries", 1, 60, 10, 12)] * 2)


def test_photo_with_enough_sure_text_gets_no_third_reading() -> None:
    from app.services.image_extractor import extract_photo

    _mock_pytesseract.image_to_data.side_effect = [_LONG, _reply([("Total", 1, 10, 10, 12)])]
    result = extract_photo(_shadowed_photo())

    assert _mock_pytesseract.image_to_data.call_count == 2
    assert "unread_notes" not in result.metadata


def test_third_reading_is_kept_only_with_enough_sure_text_and_then_carries_a_note() -> None:
    from app.services.image_extractor import extract_photo

    weak = _reply([("Total", 1, 10, 10, 12)])
    _mock_pytesseract.image_to_data.side_effect = [weak, weak, _LONG]
    result = extract_photo(_shadowed_photo())
    assert "Groceries" in result.text
    assert len(result.metadata["unread_notes"]) == 1
    # Only the third reading looks for single words instead of blocks of text.
    layouts = [call.kwargs["config"] for call in _mock_pytesseract.image_to_data.call_args_list]
    assert layouts == ["", "", "--psm 11"]

    # A few stray letters, as in a picture without print, are no reason for a review.
    _mock_pytesseract.image_to_data.side_effect = [weak, weak, _reply([("Tablecloth", 1, 10, 10, 12)])]
    result = extract_photo(_shadowed_photo())
    assert result.text == "Total"
    assert "unread_notes" not in result.metadata


@pytest.mark.parametrize("error", [RuntimeError("Tesseract process timeout"), ValueError("bad")])
def test_an_error_in_the_third_reading_keeps_the_better_of_the_first_two(error) -> None:
    from app.services.image_extractor import extract_photo

    _mock_pytesseract.image_to_data.side_effect = [
        _reply([("T", 1, 10, 10, 12)]),
        _reply([("Total", 1, 10, 10, 12)]),
        error,
    ]
    assert extract_photo(_shadowed_photo(), deadline=time.monotonic() + 60).text == "Total"


def test_third_reading_is_not_started_without_time() -> None:
    from app.services.image_extractor import extract_photo

    weak = _reply([("Total", 1, 10, 10, 12)])
    _mock_pytesseract.image_to_data.side_effect = [weak, weak]
    clock = iter([100.0, 101.0, 119.5])
    with patch("app.services.image_extractor.time.monotonic", side_effect=lambda: next(clock)):
        assert extract_photo(_shadowed_photo(), deadline=120.0).text == "Total"
    assert _mock_pytesseract.image_to_data.call_count == 2


def test_picture_with_even_light_is_read_once() -> None:
    from app.services.image_extractor import extract_photo

    _mock_pytesseract.image_to_data.side_effect = [_reply([("Total", 1, 10, 10, 12)])]
    scan = cv2.imencode(".png", np.full((200, 200), 250, np.uint8))[1].tobytes()

    assert extract_photo(scan).text == "Total"


def test_paddle_fallback_to_tesseract() -> None:
    """Falls back to tesseract when paddle is not installed."""
    from app.services import image_extractor
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.return_value = _reply(
        [
            ("Fallback", 1, 10, 10, 12),
            ("text", 1, 60, 10, 12),
        ]
    )

    # Simulate paddle not available
    original_paddle = image_extractor.HAS_PADDLE
    image_extractor.HAS_PADDLE = False
    try:
        image = np.zeros((100, 200), dtype=np.uint8)
        result = extract_image(image, engine="paddle")

        assert "Fallback" in result.text
        assert result.metadata["engine"] == "tesseract"
    finally:
        image_extractor.HAS_PADDLE = original_paddle


def test_no_engine_raises() -> None:
    """Raises RuntimeError when no OCR engine is available."""
    from app.services import image_extractor

    original_tess = image_extractor.HAS_TESSERACT
    original_paddle = image_extractor.HAS_PADDLE
    image_extractor.HAS_TESSERACT = False
    image_extractor.HAS_PADDLE = False
    try:
        image = np.zeros((100, 200), dtype=np.uint8)
        with pytest.raises(RuntimeError, match="No OCR engine"):
            image_extractor.extract_image(image, engine="tesseract")
    finally:
        image_extractor.HAS_TESSERACT = original_tess
        image_extractor.HAS_PADDLE = original_paddle


def test_paddle_singleton_init_is_thread_safe() -> None:
    """Concurrent _get_paddle_ocr() calls initialize the singleton exactly once (DXC3).

    DX3 moved extract_image into asyncio.to_thread, so concurrent paddle jobs
    reach the lazy init on worker threads at once. Without the module-level
    lock, PaddleOCR() (a heavy model load) can run more than once.
    """
    import threading

    import app.services.image_extractor as image_extractor

    init_calls: list[int] = []

    class FakePaddle:
        def __init__(self, *args, **kwargs) -> None:
            init_calls.append(1)

    original_paddle = getattr(image_extractor, "PaddleOCR", None)
    image_extractor.PaddleOCR = FakePaddle
    image_extractor.HAS_PADDLE = True
    image_extractor._paddle_instance = None
    try:
        barrier = threading.Barrier(4)

        def _worker() -> None:
            barrier.wait()
            image_extractor._get_paddle_ocr()

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        image_extractor.HAS_PADDLE = False
        image_extractor._paddle_instance = None
        if original_paddle is None:
            del image_extractor.PaddleOCR
        else:
            image_extractor.PaddleOCR = original_paddle

    assert len(init_calls) == 1, (
        f"PaddleOCR initialized {len(init_calls)} times under concurrent calls"
    )


def test_empty_image_returns_empty_text() -> None:
    """Empty image with no detected text returns empty string."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.return_value = _reply(
        [
            ("", 1, 0, 0, 12),
            ("", 1, 0, 0, 12),
            ("", 1, 0, 0, 12),
        ]
    )

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    assert result.text == ""


def test_tesseract_not_found_returns_empty() -> None:
    """Gracefully returns empty text when Tesseract binary is missing at runtime.

    TesseractNotFoundError inherits from EnvironmentError (alias for OSError),
    so we simulate it with an EnvironmentError.
    """
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.side_effect = OSError("tesseract not found")

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    assert result.text == ""
    assert result.metadata["engine"] == "tesseract"


def test_tesseract_oserror_returns_empty() -> None:
    """Gracefully returns empty text on OSError (e.g., broken tesseract install)."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.side_effect = OSError("tesseract crashed")

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    assert result.text == ""
    assert result.metadata["engine"] == "tesseract"


def test_tesseract_file_not_found_returns_empty() -> None:
    """Gracefully returns empty text on FileNotFoundError."""
    from app.services.image_extractor import extract_image

    _mock_pytesseract.image_to_data.side_effect = FileNotFoundError("tesseract binary missing")

    image = np.zeros((100, 200), dtype=np.uint8)
    result = extract_image(image, engine="tesseract")

    assert result.text == ""
    assert result.metadata["engine"] == "tesseract"
