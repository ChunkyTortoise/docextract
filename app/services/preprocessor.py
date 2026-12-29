"""Image preprocessing pipeline using OpenCV.
No app.* imports - standalone module.
"""

import struct
import time

import cv2
import numpy as np


class ParserBudgetError(ValueError):
    """Raised when input exceeds an explicit decoded-resource budget."""


def check_parse_deadline(deadline: float | None) -> None:
    """Raise TimeoutError once the cooperative parse deadline has passed."""
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError("Parsing time budget exhausted")


def image_size_from_header(data: bytes) -> tuple[int, int] | None:
    """Read declared (width, height) from PNG/JPEG/GIF/BMP headers without decoding."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:24])
            return width, height
        if data[:3] == b"\xff\xd8\xff":  # JPEG: walk markers to the SOF frame
            offset = 2
            while offset + 9 < len(data):
                if data[offset] != 0xFF:
                    offset += 1
                    continue
                marker = data[offset + 1]
                if marker in (
                    0xC0,
                    0xC1,
                    0xC2,
                    0xC3,
                    0xC5,
                    0xC6,
                    0xC7,
                    0xC9,
                    0xCA,
                    0xCB,
                    0xCD,
                    0xCE,
                    0xCF,
                ):
                    height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
                    return width, height
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    offset += 2
                    continue
                seg_len = struct.unpack(">H", data[offset + 2 : offset + 4])[0]
                offset += 2 + seg_len
        if data[:6] in (b"GIF87a", b"GIF89a"):
            width, height = struct.unpack("<HH", data[6:10])
            return width, height
        if data[:2] == b"BM":
            width, height = struct.unpack("<ii", data[18:26])
            return width, abs(height)
    except (struct.error, IndexError):
        return None
    return None


def preprocess_image(image: np.ndarray) -> np.ndarray:
    """Full preprocessing pipeline: grayscale -> deskew -> adaptive threshold -> CLAHE.

    Args:
        image: BGR or grayscale numpy array from cv2.imread or in-memory decode

    Returns:
        Preprocessed grayscale numpy array
    """
    # Step 1: Convert to grayscale
    if len(image.shape) == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    else:
        gray = image.copy()

    # Step 2: Deskew
    deskewed = _deskew(gray)

    # Step 3: Adaptive threshold (binarization)
    binary = cv2.adaptiveThreshold(  # noqa: F841
        deskewed,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        11,
        2,
    )

    # Step 4: CLAHE (Contrast Limited Adaptive Histogram Equalization)
    # Apply to original gray (not binary) for better OCR
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(deskewed)

    return enhanced


def _deskew(gray: np.ndarray) -> np.ndarray:
    """Straighten a page that was scanned a few degrees off level.

    A page is turned only when its rows of text show a clear tilt of 0.5 to 10
    degrees. Upright, blank and noisy pages come back unchanged. A page lying on its
    side is not corrected: the tilt of the rows does not say which way is up.
    """
    angle = _text_tilt(gray)
    if abs(angle) < _MIN_TILT:
        return gray

    h, w = gray.shape
    rotation_matrix = cv2.getRotationMatrix2D((w // 2, h // 2), angle, 1.0)
    return cv2.warpAffine(
        gray,
        rotation_matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


# Tilts are in degrees. _MIN_PEAK was set on generated pages: pages of text peaked at
# 3.7 times the median score or more, noise and specks at 1.4 times or less.
_MIN_TILT = 0.5
_MAX_TILT = 10
_MIN_LETTERS = 20
_MIN_PEAK = 2.0


def _text_tilt(gray: np.ndarray) -> float:
    """Angle that levels the rows of text, for getRotationMatrix2D. 0.0 if unclear.

    Tries small angles and keeps the one where rows of letters and the gaps between
    them stand out most. The smallest box around the ink (cv2.minAreaRect) is not used:
    it follows the layout of the page, so one page number in a corner can tilt it by
    28 degrees, and it covers the whole sheet when the paper is not pure white.
    """
    h, w = gray.shape
    if h < 10 or w < 10:
        return 0.0

    # About one megapixel is enough to see rows, and keeps the cost the same for all.
    scale = min(1.0, (1_000_000 / (h * w)) ** 0.5)
    w, h = round(w * scale), round(h * scale)
    if h < 10 or w < 10:
        return 0.0
    small = cv2.resize(gray, (w, h), interpolation=cv2.INTER_AREA)

    # Ink is what differs from the paper around it, so dark paper and shading are fine.
    difference = cv2.absdiff(small, cv2.medianBlur(small, 31))
    ink = cv2.threshold(difference, 20, 1, cv2.THRESH_BINARY)[1]

    # Keep shapes the size of a letter or word; drop specks, ruled lines and page edges.
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    widths, heights, areas = (
        stats[:, i] for i in (cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT, cv2.CC_STAT_AREA)
    )
    largest = (h * w) ** 0.5 / 8
    is_letter: np.ndarray = (
        (widths <= largest) & (heights <= largest) & (heights >= 3) & (areas >= 5)
    )
    is_letter[0] = False  # the background
    if np.count_nonzero(is_letter) < _MIN_LETTERS:
        return 0.0
    letters = is_letter[labels].astype(np.uint8)

    # Score upright strips, so that columns with uneven rows do not blur each other.
    strips = list(range(0, w, 250))

    def row_contrast(angle: float) -> float:
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        turned = cv2.warpAffine(letters, matrix, (w, h), flags=cv2.INTER_NEAREST)
        rows = np.add.reduceat(turned, strips, axis=1, dtype=np.float64)
        return float((np.diff(rows, axis=0) ** 2).sum())

    coarse = [half / 2 for half in range(-2 * _MAX_TILT, 2 * _MAX_TILT + 1)]
    scores = [row_contrast(angle) for angle in coarse]
    best = int(np.argmax(scores))
    if scores[best] < _MIN_PEAK * float(np.median(scores)):
        return 0.0
    if best in (0, len(coarse) - 1):
        return 0.0  # still rising at the limit: the real tilt is larger, or not a tilt
    return max((coarse[best] + tenth / 10 for tenth in range(-4, 5)), key=row_contrast)


def preprocess_bytes(image_bytes: bytes, max_pixels: int | None = None) -> np.ndarray:
    """Preprocess image from raw bytes.

    When max_pixels is set, the declared header dimensions are checked before
    decoding so an oversized image fails fast instead of allocating first.
    """
    size = image_size_from_header(image_bytes)
    if max_pixels is not None and size is not None:
        width, height = size
        if width * height > max_pixels:
            raise ParserBudgetError(
                f"Image dimensions {width}x{height} exceed decoded-pixel budget {max_pixels}"
            )
    arr = np.frombuffer(image_bytes, np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Could not decode image bytes")
    if max_pixels is not None and image.shape[0] * image.shape[1] > max_pixels:
        raise ParserBudgetError(
            f"Decoded image {image.shape[1]}x{image.shape[0]} exceeds pixel budget {max_pixels}"
        )
    return preprocess_image(image)
