"""Document embedding using Google Gemini Embedding API."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import TYPE_CHECKING

from google import genai
from google.genai import types as genai_types

from app.config import settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "gemini-embedding-2-preview"
OUTPUT_DIM = 768
MAX_CHARS = 2048
MAX_BATCH = 100  # texts in one request; other projects report that the API refuses more


@lru_cache(maxsize=1)
def _get_client() -> genai.Client:
    """Create and cache a Gemini client."""
    logger.info("Initialising Gemini embedding client (model: %s)", EMBEDDING_MODEL)
    return genai.Client(api_key=settings.gemini_api_key.get_secret_value())


async def embed(text: str, db: AsyncSession | None = None) -> list[float]:
    """Embed a single text string.

    Returns:
        768-dimensional float vector
    """
    from app.services.llm_tracer import trace_llm_call

    client = _get_client()
    async with trace_llm_call(db, EMBEDDING_MODEL, "embed"):  # noqa: F841
        result = await client.aio.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=[text[:MAX_CHARS]],
            config=genai_types.EmbedContentConfig(
                task_type="RETRIEVAL_DOCUMENT",
                output_dimensionality=OUTPUT_DIM,
            ),
        )
    return list(result.embeddings[0].values)


async def embed_batch(texts: list[str], db: AsyncSession | None = None) -> list[list[float]]:
    """Embed each text on its own, with one request per MAX_BATCH texts.

    Raises on the first request that fails, and when the API returns a different number of
    vectors than it was given texts.
    """
    from app.services.llm_tracer import trace_llm_call

    if not texts:
        return []
    client = _get_client()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), MAX_BATCH):
        # gemini-embedding-2 joins the parts of one content into one vector
        # (https://ai.google.dev/gemini-api/docs/embeddings), so each text is its own Content.
        # The installed SDK already sends plain strings separately. This is a safeguard.
        contents = [
            genai_types.Content(parts=[genai_types.Part(text=t[:MAX_CHARS])])
            for t in texts[start : start + MAX_BATCH]
        ]
        async with trace_llm_call(db, EMBEDDING_MODEL, "embed"):  # noqa: F841
            result = await client.aio.models.embed_content(
                model=EMBEDDING_MODEL,
                contents=contents,
                config=genai_types.EmbedContentConfig(
                    task_type="RETRIEVAL_DOCUMENT",
                    output_dimensionality=OUTPUT_DIM,
                ),
            )
        if len(result.embeddings) != len(contents):
            raise ValueError(
                f"Embedding API returned {len(result.embeddings)} vector(s) "
                f"for {len(contents)} texts"
            )
        vectors.extend(list(e.values) for e in result.embeddings)
    return vectors
