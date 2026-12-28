"""BM25 text search index for hybrid search."""

from __future__ import annotations

import re

from rank_bm25 import BM25Okapi

from app.services.chunker import split_for_index

# Words that mostly say how a question is asked, not what it is about. "may", "will", "can",
# "no", "us" and "it" are left out, because they often carry meaning in a document.
_FUNCTION_WORDS = frozenset(
    "a about after all an and any are as at be been before being between but by could did "
    "do does for from had has have he her his how i if in into is its me my not of on or our "
    "she should so than that the their them then there these they this those to under was we "
    "were what when where which who whom whose why with would you your".split()
)


def _tokenize(text: str) -> list[str]:
    """Simple whitespace + punctuation tokenizer."""
    return re.findall(r"\b\w+\b", text.lower())


def build_index(texts: list[str]) -> BM25Okapi:
    """Build a BM25Okapi index from a list of text strings.

    Handles empty corpus by providing a placeholder document so BM25Okapi
    does not raise ZeroDivisionError; the placeholder has no effect on
    real queries because search_bm25 filters by score > 0.
    """
    tokenized = [_tokenize(t) for t in texts] if texts else [["__empty__"]]
    return BM25Okapi(tokenized)


def search_bm25(
    query: str,
    index: BM25Okapi,
    record_ids: list[str],
    limit: int = 10,
) -> list[tuple[str, float]]:
    """Search BM25 index, return (record_id, score) pairs sorted by score desc.

    Returns up to `limit` results with score > 0.
    """
    tokens = _tokenize(query)
    if not tokens:
        return []
    scores = index.get_scores(tokens)
    ranked = sorted(
        zip(record_ids, scores),
        key=lambda x: x[1],
        reverse=True,
    )
    return [(rid, score) for rid, score in ranked[:limit] if score > 0]


def best_passage(query: str, text: str) -> str:
    """The piece of *text* that shares the most words with *query*, rare words counting more.

    Function words are left out, unless the query has no other words. BM25 itself is no use here: with two or three pieces it gives most words a weight of 0.
    """
    passages = split_for_index(text)
    if len(passages) < 2:
        return text
    words = [set(_tokenize(p)) for p in passages]
    asked = set(_tokenize(query))
    asked = asked - _FUNCTION_WORDS or asked
    weights = {t: 1 / n for t in asked if (n := sum(t in w for w in words))}
    scores = [sum(weights[t] for t in weights.keys() & w) for w in words]
    return passages[scores.index(max(scores))]
