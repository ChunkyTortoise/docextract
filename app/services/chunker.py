"""Text chunkers: pages for LLM processing, fixed-size pieces for the search index."""

import re

from app.services.prompt_config import config as _prompt_config
from app.utils.tokens import estimate_tokens

# Sourced from prompt_config so autoresearch can tune them; keep as module-level
# names so existing imports (tests, other modules) continue to work.
MAX_CHUNK_TOKENS = _prompt_config.params.max_chunk_tokens
OVERLAP_CHARS = _prompt_config.params.overlap_chars
PAGE_MARKER_PREFIX = "---PAGE "

# A piece is embedded with a title. The embedder cuts what is longer than its MAX_CHARS, so raise
# that too when these grow.
INDEX_CHUNK_CHARS = 2000
INDEX_OVERLAP_CHARS = 200
INDEX_TITLE_CHARS = 150


def chunk_text(text: str) -> list[str]:
    """Split text into chunks suitable for LLM processing.

    Strategy:
    1. Split on page markers if present
    2. If any page chunk > MAX_CHUNK_TOKENS, split further
    3. Add 200-char overlap between chunks

    Returns:
        List of text chunks maintaining reading order
    """
    if not text.strip():
        return []

    # Split on page markers
    if PAGE_MARKER_PREFIX in text:
        pages = _split_on_page_markers(text)
    else:
        pages = [text]

    # Split oversized pages and add overlap
    chunks: list[str] = []
    for page in pages:
        sub_chunks = _split_if_oversized(page)
        if chunks and sub_chunks:
            # Add overlap: prepend end of previous chunk
            overlap = chunks[-1][-OVERLAP_CHARS:] if len(chunks[-1]) > OVERLAP_CHARS else chunks[-1]
            sub_chunks[0] = overlap + sub_chunks[0]
        chunks.extend(sub_chunks)

    return chunks


def _split_on_page_markers(text: str) -> list[str]:
    """Split text on ---PAGE n--- markers."""
    parts = re.split(r"\n---PAGE \d+---\n", text)
    return [p.strip() for p in parts if p.strip()]


def _split_if_oversized(text: str) -> list[str]:
    """Split text at sentence boundaries if it exceeds MAX_CHUNK_TOKENS."""
    if estimate_tokens(text) <= MAX_CHUNK_TOKENS:
        return [text]

    # Split at sentence boundaries
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""

    for sentence in sentences:
        candidate = (current + " " + sentence).strip() if current else sentence
        if estimate_tokens(candidate) > MAX_CHUNK_TOKENS and current:
            chunks.append(current)
            current = sentence
        else:
            current = candidate

    if current:
        chunks.append(current)

    return chunks if chunks else [text]


def index_spans(text: str) -> list[tuple[int, int]]:
    """Start and end of the pieces of *text* to index. Together they cover all of it.

    A piece has at most INDEX_CHUNK_CHARS characters and shares at least INDEX_OVERLAP_CHARS
    with the one before, so a sentence on the edge is whole in one of them. Pieces start and
    end between words, unless the text has no space to cut at. Blank pieces are left out.
    """
    spans: list[tuple[int, int]] = []
    start = 0
    while start < len(text):
        end = len(text)
        if end - start > INDEX_CHUNK_CHARS:
            limit = start + INDEX_CHUNK_CHARS
            end = _between_words(text, limit, limit - INDEX_CHUNK_CHARS // 2)
        if text[start:end].strip():
            spans.append((start, end))
        if end == len(text):
            break
        overlap = end - INDEX_OVERLAP_CHARS
        start = _between_words(text, overlap, overlap - INDEX_OVERLAP_CHARS)
    return spans


def split_for_index(text: str) -> list[str]:
    """The pieces of *text* that index_spans marks."""
    return [text[start:end] for start, end in index_spans(text)]


def title_for_index(text: str) -> str:
    """The opening of *text* on one line, cut at a word. It says which document a piece is from.

    Pass the text that is stored, after redaction: the title goes to the embedding provider.
    """
    opening = " ".join(re.sub(r"---PAGE \d+---", " ", text).split())
    if len(opening) > INDEX_TITLE_CHARS:
        opening = opening[:INDEX_TITLE_CHARS].rsplit(" ", 1)[0]
    return opening or "none"  # what Google's format has for a missing title


def _between_words(text: str, position: int, floor: int) -> int:
    """The last place after *floor* and up to *position* that does not split a word."""
    for place in range(position, floor, -1):
        if text[place - 1].isspace() or text[place].isspace():
            return place
    return position
