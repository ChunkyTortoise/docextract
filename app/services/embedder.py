"""Document embedding using Google Gemini Embedding API."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from functools import lru_cache
from typing import TYPE_CHECKING

from google import genai
from google.genai import types as genai_types

from app.config import settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "gemini-embedding-2"
OUTPUT_DIM = 768
# Longest text sent, format included. A piece of 2,000 characters with a title of 150 has 2,166.
MAX_CHARS = 2200
# Texts in one request. The live API accepted 100 on 2026-12-28, about 200,000 characters.
MAX_BATCH = 100
# Longest wait before sending again, for all the requests of one document together. A per-minute
# quota is free again within 60 seconds. The worker also passes the time its job must be done.
MAX_WAIT_SECONDS = 90.0


# gemini-embedding-2 has no task_type. It reads the task from the text, in these two formats
# (https://ai.google.dev/gemini-api/docs/embeddings). A question and the pieces it is compared
# with need both: docs/evidence/2026-12-28-search-format has the measurements.
def format_question(question: str) -> str:
    """What is embedded for a search question."""
    return f"task: search result | query: {question}"


def format_piece(title: str, piece: str) -> str:
    """What is embedded for a piece of a document. The plain piece is what is stored."""
    return f"title: {title} | text: {piece}"


@lru_cache(maxsize=1)
def _get_client() -> genai.Client:
    """Create and cache a Gemini client."""
    logger.info("Initialising Gemini embedding client (model: %s)", EMBEDDING_MODEL)
    return genai.Client(api_key=settings.gemini_api_key.get_secret_value())


def _retry_delay(error: Exception, attempt: int) -> float | None:
    """Seconds until the request may be sent again. None when waiting will not help.

    A rate limit (429) and a server error (5xx) pass with time. Anything else, and an error
    without a status code, does not.
    """
    code = getattr(error, "code", None)
    if not isinstance(code, int) or not (code == 429 or 500 <= code < 600):
        return None
    text = str(error)  # the SDK puts the whole response body in it
    if re.search(r"per_?\s?day", text, re.IGNORECASE):
        return None
    asked = re.search(r"retryDelay\W+([\d.]+)s", text) or re.search(r"retry in ([\d.]+)s", text)
    seconds = float(asked[1]) if asked else 5.0 * 2**attempt
    # retryDelay drops the fraction of a second, so add at least one. The rest is random: jobs
    # that were refused together should not all come back at the same moment.
    return seconds + random.uniform(1.0, 2.0)  # nosec B311


async def _embed_content(
    contents: list, db: AsyncSession | None, max_wait: float, deadline: float | None = None
) -> tuple[list[list[float]], float]:
    """Send one request. Wait and send it again after a rate limit or a server error.

    Returns the vectors and the seconds waited. Raises the error when the next wait would
    take the total past *max_wait*, or when that wait and a request as slow as the failed one
    would end after *deadline* (a time.monotonic() value).
    """
    from app.services.llm_tracer import trace_llm_call

    client = _get_client()
    waited = 0.0
    attempt = 0
    while True:
        sent = time.monotonic()
        try:
            async with trace_llm_call(db, EMBEDDING_MODEL, "embed"):
                result = await client.aio.models.embed_content(
                    model=EMBEDDING_MODEL,
                    contents=contents,
                    config=genai_types.EmbedContentConfig(
                        output_dimensionality=OUTPUT_DIM,
                    ),
                )
            return [list(e.values) for e in result.embeddings], waited
        except Exception as error:
            delay = _retry_delay(error, attempt)
            if delay is None or waited + delay > max_wait:
                raise
            # The next answer may take as long as this one did.
            now = time.monotonic()
            if deadline is not None and now + delay + (now - sent) > deadline:
                raise
            logger.warning(
                "Embedding request failed with %s, trying again in %.0f s",
                getattr(error, "code", None),
                delay,
            )
        await asyncio.sleep(delay)
        waited += delay
        attempt += 1


async def embed(question: str, db: AsyncSession | None = None) -> list[float]:
    """Embed a search question. Documents go through embed_batch, in another format.

    A search calls this while someone waits for the answer, so a refusal is raised at once.

    Returns:
        768-dimensional float vector
    """
    vectors, _ = await _embed_content([format_question(question)[:MAX_CHARS]], db, max_wait=0)
    return vectors[0]


async def embed_batch(
    texts: list[str], db: AsyncSession | None = None, deadline: float | None = None
) -> list[list[float]]:
    """Embed each text on its own, with one request per MAX_BATCH texts.

    The texts are sent as they are. Pieces of a document go through format_piece first.

    Waits up to MAX_WAIT_SECONDS in all after a rate limit or a server error: the caller has
    already paid for the extraction, and starting the job again would pay for it again. No wait
    ends after *deadline*, a time.monotonic() value.

    Raises on the first request that fails for good, and when the API returns a different number
    of vectors than it was given texts.
    """
    vectors: list[list[float]] = []
    left = MAX_WAIT_SECONDS
    for start in range(0, len(texts), MAX_BATCH):
        # gemini-embedding-2 joins the parts of one content into one vector
        # (https://ai.google.dev/gemini-api/docs/embeddings), so each text is its own Content.
        # The installed SDK already sends plain strings separately. This is a safeguard.
        contents = [
            genai_types.Content(parts=[genai_types.Part(text=t[:MAX_CHARS])])
            for t in texts[start : start + MAX_BATCH]
        ]
        batch, waited = await _embed_content(contents, db, left, deadline)
        left -= waited
        if len(batch) != len(contents):
            raise ValueError(
                f"Embedding API returned {len(batch)} vector(s) for {len(contents)} texts"
            )
        vectors.extend(batch)
    return vectors
