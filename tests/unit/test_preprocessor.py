import shutil

import cv2
import numpy as np
import pytest

from app.services.preprocessor import _deskew, flatten_photo, preprocess_bytes, preprocess_image


def make_test_image(h: int = 100, w: int = 200, gray: bool = False) -> np.ndarray:
    """Create a synthetic test image."""
    if gray:
        return np.random.randint(0, 256, (h, w), dtype=np.uint8)
    return np.random.randint(0, 256, (h, w, 3), dtype=np.uint8)


def test_preprocess_bgr_image():
    img = make_test_image()
    result = preprocess_image(img)
    assert result.shape == (100, 200)  # grayscale


def test_preprocess_grayscale_image():
    img = make_test_image(gray=True)
    result = preprocess_image(img)
    assert len(result.shape) == 2


def test_preprocess_small_image():
    """Should not crash on small images."""
    img = make_test_image(h=5, w=5)
    result = preprocess_image(img)
    assert result is not None


def test_preprocess_white_image():
    """Pure white image should not crash."""
    img = np.full((100, 200, 3), 255, dtype=np.uint8)
    result = preprocess_image(img)
    assert result is not None


def test_preprocess_bytes():
    """Test preprocessing from encoded bytes."""
    import cv2

    img = make_test_image()
    _, encoded = cv2.imencode(".png", img)
    result = preprocess_bytes(encoded.tobytes())
    assert result is not None


def test_preprocess_bytes_invalid_data():
    """Invalid image bytes raise ValueError."""
    with pytest.raises(ValueError, match="Could not decode"):
        preprocess_bytes(b"not-an-image")


def test_preprocess_bytes_jpeg():
    """JPEG encoded bytes are preprocessed correctly."""
    import cv2

    img = make_test_image(h=50, w=80)
    _, encoded = cv2.imencode(".jpg", img)
    result = preprocess_bytes(encoded.tobytes())
    assert len(result.shape) == 2  # grayscale


def test_deskew_preserves_dimensions():
    """Deskew does not change image dimensions."""
    img = make_test_image(h=100, w=200)
    result = preprocess_image(img)
    assert result.shape == (100, 200)


def test_flatten_photo_leaves_even_light_alone():
    page = np.full((400, 300), 240, np.uint8)
    cv2.putText(page, "Total 43,500", (20, 200), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
    assert flatten_photo(page) is None


def test_flatten_photo_evens_out_a_shadow():
    page = np.full((400, 300, 3), 220, np.uint8)
    page[:, 150:] = 90
    flat = flatten_photo(page)
    assert flat is not None
    # Paper on both sides of the edge is now equally bright.
    assert flat[:, 200].min() > 240
    assert flat[:, -200].min() > 240


@pytest.mark.parametrize("shape", [(1, 1), (9, 400), (10, 10), (12, 3000), (3000, 12)])
def test_flatten_photo_accepts_any_size(shape):
    photo = np.zeros(shape, np.uint8)
    photo[:, shape[1] // 2 :] = 200
    flatten_photo(photo)


# --- deskew: which way is up ---------------------------------------------------
# Pages are drawn here with a thick rule as the lowest ink, so the tilt that is left
# can be read from the rule itself and not from the code under test.

WHITE, OFF_WHITE, DARK = (255, 0), (238, 30), (20, 230)  # (paper, ink)
PAPERS = [
    pytest.param(WHITE, id="white"),
    pytest.param(OFF_WHITE, id="off-white"),
    pytest.param(DARK, id="dark"),
]
SIZES = [pytest.param((2200, 1700), id="portrait"), pytest.param((1700, 2200), id="landscape")]
ROWS = [
    "INVOICE INV-7731",
    "Vendor Harbor Supply",
    "Date 2026-11-04",
    "Widget A 2 x 12.00 24.00",
    "Widget B 1 x 25.00 25.00",
    "Total 49.00",
]


def write(page: np.ndarray, text: str, x: int, y: int, ink: int, scale: float = 1.6) -> None:
    cv2.putText(page, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, ink, 3, cv2.LINE_AA)


def make_page(size=(2200, 1700), paper=WHITE, rule: bool = True) -> np.ndarray:
    background, ink = paper
    page = np.full(size, background, dtype=np.uint8)
    for row in range(12):
        write(page, ROWS[row % len(ROWS)], 250, 350 + row * 80, ink)
    if rule:
        page[1340:1350, 250:1450] = ink
    return page


def tilt(page: np.ndarray, degrees: float) -> np.ndarray:
    """Turn a page counter-clockwise by a few degrees, as a crooked scan would be."""
    h, w = page.shape
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), degrees, 1.0)
    return cv2.warpAffine(
        page, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def rule_tilt(page: np.ndarray, paper, left: int = 500, right: int = 1200) -> float:
    """Counter-clockwise tilt of the rule under the text, in degrees."""
    background, ink = paper
    is_ink = np.abs(page.astype(int) - background) > abs(ink - background) / 2
    lowest = [np.flatnonzero(is_ink[:, x])[-1] for x in (left, right)]
    return float(np.degrees(np.arctan2(lowest[0] - lowest[1], right - left)))


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("size", SIZES)
def test_deskew_leaves_an_upright_page_alone(size, paper):
    page = make_page(size, paper)
    np.testing.assert_array_equal(_deskew(page), page)


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("degrees", [-7, -3, -1.5, 1.5, 3, 7])
def test_deskew_straightens_a_tilted_page(size, paper, degrees):
    crooked = tilt(make_page(size, paper), degrees)
    assert rule_tilt(crooked, paper) == pytest.approx(degrees, abs=0.2)

    straight = _deskew(crooked)

    assert straight.shape == crooked.shape
    assert abs(rule_tilt(straight, paper)) <= 0.5
    # Same way up as the page that was drawn, not on its side or upside down.
    upright = make_page(size, paper).astype(int)
    assert np.abs(straight - upright).mean() < np.abs(crooked - upright).mean()


def _page_number_in_the_corner() -> np.ndarray:
    page = make_page(rule=False)
    write(page, "3", 1600, 2150, 0)
    return page


def _black_speck_in_the_corner() -> np.ndarray:
    page = make_page(rule=False)
    page[2190:, 1690:] = 0
    return page


def _signature_line_drawn_at_an_angle() -> np.ndarray:
    page = make_page(rule=False)
    cv2.line(page, (100, 1800), (1600, 1600), 0, 8)
    return page


def _two_columns_half_a_row_apart() -> np.ndarray:
    page = np.full((2200, 1700), 255, dtype=np.uint8)
    for row in range(24):
        write(page, ROWS[row % len(ROWS)], 100, 250 + row * 50, 0, 1.0)
        write(page, ROWS[row % len(ROWS)], 950, 267 + row * 50, 0, 1.0)
    return page


@pytest.mark.parametrize(
    "draw",
    [
        _page_number_in_the_corner,
        _black_speck_in_the_corner,
        _signature_line_drawn_at_an_angle,
        _two_columns_half_a_row_apart,
    ],
)
def test_deskew_ignores_the_shape_of_the_layout(draw):
    """The smallest box around all the ink can be tilted on a page that is upright."""
    page = draw()
    np.testing.assert_array_equal(_deskew(page), page)


@pytest.mark.parametrize("degrees", [-3, 3])
def test_deskew_straightens_columns_that_do_not_line_up(degrees):
    upright = _two_columns_half_a_row_apart()
    straight = _deskew(tilt(upright, degrees))
    # A reference turned back by the known angle; half a degree off differs far more.
    wanted = tilt(tilt(upright, degrees), -degrees).astype(int)
    half_degree_off = tilt(tilt(upright, degrees), -degrees + 0.5).astype(int)
    assert np.abs(straight - wanted).mean() < np.abs(half_degree_off - wanted).mean()


def _blank(level: int) -> np.ndarray:
    return np.full((2200, 1700), level, dtype=np.uint8)


def _blank_scan() -> np.ndarray:
    grain = np.random.default_rng(0).normal(235, 5, (2200, 1700))
    return np.clip(grain, 0, 255).astype(np.uint8)


def _only_a_page_number() -> np.ndarray:
    page = _blank(245)
    write(page, "Page 3", 760, 2100, 0)
    return page


def _only_specks() -> np.ndarray:
    page, rng = _blank(245), np.random.default_rng(3)
    for y, x in zip(rng.integers(0, 2190, 12), rng.integers(0, 1690, 12), strict=True):
        page[y : y + 6, x : x + 6] = 0
    return page


@pytest.mark.parametrize(
    "draw",
    [
        pytest.param(lambda: _blank(255), id="white"),
        pytest.param(lambda: _blank(238), id="off-white"),
        pytest.param(lambda: _blank(0), id="black"),
        pytest.param(_blank_scan, id="blank scan"),
        pytest.param(_only_a_page_number, id="page number"),
        pytest.param(_only_specks, id="specks"),
    ],
)
def test_deskew_leaves_a_blank_or_nearly_blank_page_alone(draw):
    page = draw()
    np.testing.assert_array_equal(_deskew(page), page)


@pytest.mark.parametrize("blur", [0, 2, 4, 6])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_deskew_leaves_noise_alone(seed, blur):
    noise = np.random.default_rng(seed).integers(0, 256, (2200, 1700), dtype=np.uint8)
    if blur:
        noise = cv2.GaussianBlur(noise, (0, 0), blur)
        noise = cv2.normalize(noise, None, 0, 255, cv2.NORM_MINMAX)
    np.testing.assert_array_equal(_deskew(noise), noise)


@pytest.mark.parametrize("degrees", [0, -3, 3])
def test_deskew_reads_the_tilt_through_scanner_grain(degrees):
    grain = np.random.default_rng(1).normal(0, 12, (2200, 1700))
    page = tilt(make_page(paper=(225, 0)), degrees) + grain
    straight = _deskew(np.clip(page, 0, 255).astype(np.uint8))
    assert abs(rule_tilt(cv2.medianBlur(straight, 5), (225, 0))) <= 0.5


def test_deskew_straightens_a_long_receipt():
    """A till receipt is many times longer than wide; its text must stay readable."""
    receipt = np.full((5000, 600), 240, dtype=np.uint8)
    for row in range(100):
        write(receipt, ROWS[row % len(ROWS)], 90, 300 + row * 44, 30, 0.8)
    receipt[4710:4716, 60:540] = 30
    np.testing.assert_array_equal(_deskew(receipt), receipt)
    for degrees in (-2, 2):
        straight = _deskew(tilt(receipt, degrees))
        assert abs(rule_tilt(straight, OFF_WHITE, left=200, right=400)) <= 0.5


@pytest.mark.parametrize("quarter_turns", [1, 2, 3])
def test_deskew_does_not_turn_a_page_that_is_on_its_side(quarter_turns):
    """Deskew corrects small tilts only. It cannot tell which way is up."""
    page = np.rot90(make_page(paper=OFF_WHITE), quarter_turns).copy()
    np.testing.assert_array_equal(_deskew(page), page)


@pytest.mark.parametrize("size", [(0, 0), (1, 1), (9, 400), (10, 10), (10, 20000), (20000, 10)])
@pytest.mark.parametrize("level", [0, 240])
def test_deskew_accepts_odd_sizes(size, level):
    image = np.full(size, level, dtype=np.uint8)
    np.testing.assert_array_equal(_deskew(image), image)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="needs the tesseract program")
@pytest.mark.parametrize("degrees", [0, -3, 3])
def test_scanned_page_is_read_after_preprocessing(degrees):
    """The whole step before OCR, on off-white paper as a scanner sees it."""
    from app.services.image_extractor import extract_image

    page = tilt(make_page(paper=OFF_WHITE), degrees)
    text = extract_image(preprocess_image(page)).text
    for word in ("INV-7731", "Harbor", "Supply", "2026-11-04", "49.00"):
        assert word in text
