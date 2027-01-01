"""Persisted knowledge-graph store: a JSON file that the API and the worker both write.

A write holds a lock file, starts from what is on disk and replaces the file in one step.
Memory is only a cache for searches, reloaded when the file changes.
"""

from __future__ import annotations

import fcntl
import logging
import os
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import settings
from app.services.graph_rag.extractor import EntityExtractor
from app.services.graph_rag.knowledge_graph import KnowledgeGraph, chunk_text
from app.services.graph_rag.retriever import GraphRetriever, RetrievedChunk

logger = logging.getLogger(__name__)

_lock = threading.Lock()  # guards the cache only, so a search never waits for a rebuild
_corpus: KnowledgeGraph | None = None
_corpus_stamp: tuple[str, int, int, int] | None = None


def _store_path() -> Path:
    return Path(settings.graph_store_path)


def _stamp() -> tuple[str, int, int, int] | None:
    """Changes whenever the file is replaced. None when there is no file."""
    path = _store_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _load_from_disk(*, strict: bool = False) -> KnowledgeGraph:
    """An unreadable file reads as empty, unless *strict*, which raises instead."""
    path = _store_path()
    if path.exists():
        try:
            return KnowledgeGraph.from_json(path.read_text())
        except Exception as exc:
            if strict:
                raise
            logger.warning("Failed to load graph store %s: %s", path, exc)
    return KnowledgeGraph(extractor=EntityExtractor(use_llm=False))


def _save_to_disk(kg: KnowledgeGraph) -> None:
    path = _store_path()
    temporary = path.with_name(f"{path.name}.tmp")
    try:
        temporary.write_text(kg.to_json())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _write_lock() -> Iterator[None]:
    """One writer at a time, across the threads and processes that share the file."""
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # freed when the file closes
        yield


def _remember(kg: KnowledgeGraph | None) -> None:
    global _corpus, _corpus_stamp
    with _lock:
        _corpus, _corpus_stamp = kg, _stamp()


def _ensure_corpus() -> KnowledgeGraph:
    global _corpus, _corpus_stamp
    stamp = _stamp()
    if _corpus is None or stamp != _corpus_stamp:
        # Stamp taken before the read, so a write in between is picked up next time
        _corpus, _corpus_stamp = _load_from_disk(), stamp
    return _corpus


def get_corpus() -> KnowledgeGraph:
    with _lock:
        return _ensure_corpus()


def reset_corpus(kg: KnowledgeGraph | None = None) -> None:
    """Reset in-process cache (for tests)."""
    _remember(kg)


def index_document(doc_id: str, text: str) -> None:
    """Add a document to the store.

    Raises if the file cannot be read. Starting from empty would drop every other document.
    """
    if not text.strip():
        return
    chunks = chunk_text(text)
    with _write_lock():
        kg = _load_from_disk(strict=True)
        kg.add_document(doc_id, text, chunks)
        _save_to_disk(kg)
        _remember(kg)


def remove_documents(doc_ids: Iterable[str]) -> None:
    """Take the text and entities of *doc_ids* out of the store.

    Raises if the file cannot be read or written, as the text may then still be in it.
    """
    doomed = set(doc_ids)
    if not doomed or not _store_path().exists():
        return
    with _write_lock():
        kg = _load_from_disk(strict=True)
        if kg.remove_documents(doomed):
            _save_to_disk(kg)
            _remember(kg)


def search_graph(query: str, k: int = 5) -> list[RetrievedChunk]:
    with _lock:
        kg = _ensure_corpus()
        retriever = GraphRetriever(kg)
        retriever.build_index()
        return retriever.retrieve(query, k=k)
