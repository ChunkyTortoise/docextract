"""MIME-type-based routing to appropriate extractor."""

from __future__ import annotations

import asyncio
import logging
import time

from app.config import settings
from app.services.email_extractor import extract_eml, extract_msg_file
from app.services.image_extractor import extract_photo
from app.services.pdf_extractor import ExtractedContent, extract_pdf

logger = logging.getLogger(__name__)

IMAGE_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/tiff",
    "image/bmp",
    "image/gif",
    "image/webp",
}


class UnsupportedMimeType(Exception):  # noqa: N818
    pass


async def _read_photo(file_bytes: bytes, deadline: float | None) -> ExtractedContent:
    return await asyncio.to_thread(
        extract_photo,
        file_bytes,
        engine=settings.ocr_engine,
        max_pixels=settings.parser_max_image_pixels,
        deadline=deadline,
    )


async def ingest(
    file_bytes: bytes,
    mime_type: str,
    filename: str,
    deadline: float | None = None,
) -> ExtractedContent:
    """Route document to appropriate extractor based on MIME type.

    Async end to end so callers inside a running event loop (the ARQ worker)
    never hit nested ``asyncio.run``. CPU-bound sync parsers (PDF, OCR,
    preprocessing) run in a worker thread via ``asyncio.to_thread`` so
    concurrent jobs do not serialize behind one parse.

    Args:
        file_bytes: Raw file content
        mime_type: Detected MIME type
        filename: Original filename (for logging)

    Returns:
        ExtractedContent with text and metadata

    Raises:
        UnsupportedMimeType: If MIME type is not supported
    """
    start = time.monotonic()

    if mime_type == "application/pdf":
        result = await asyncio.to_thread(extract_pdf, file_bytes, deadline=deadline)
    elif mime_type in IMAGE_MIME_TYPES:
        if settings.ocr_engine == "vision" or settings.vision_extraction_enabled:
            from app.services.vision_extractor import (
                IMAGE_MIME_TYPES as VISION_MIME_TYPES,
            )
            from app.services.vision_extractor import (
                extract_vision,
            )

            if mime_type in VISION_MIME_TYPES:
                vision_result = await extract_vision(file_bytes, mime_type)
                result = ExtractedContent(
                    text=vision_result.text,
                    metadata=vision_result.metadata,
                    page_count=vision_result.page_count,
                    tables=vision_result.tables,
                )
            else:
                result = await _read_photo(file_bytes, deadline)
        else:
            result = await _read_photo(file_bytes, deadline)
    elif mime_type == "message/rfc822":
        result = await asyncio.to_thread(extract_eml, file_bytes, deadline=deadline)
    elif mime_type == "application/vnd.ms-outlook":
        result = await asyncio.to_thread(extract_msg_file, file_bytes, deadline=deadline)
    elif mime_type == "text/plain":
        text = file_bytes.decode("utf-8", errors="replace")
        result = ExtractedContent(text=text, page_count=1)
    else:
        raise UnsupportedMimeType(f"Unsupported MIME type: {mime_type}")

    elapsed_ms = int((time.monotonic() - start) * 1000)
    logger.info(
        "Ingestion complete",
        extra={
            "mime_type": mime_type,
            "doc_filename": filename,
            "file_size_bytes": len(file_bytes),
            "extraction_time_ms": elapsed_ms,
            "page_count": result.page_count,
        },
    )
    return result
