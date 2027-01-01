"""Deleting a document takes its text out of the graph store, whatever another process holds."""

from __future__ import annotations

import importlib.util
import logging
import threading
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.document import Document
from app.models.job import ExtractionJob
from app.models.record import ExtractedRecord
from app.services.graph_rag import store
from app.services.graph_rag.knowledge_graph import KnowledgeGraph, chunk_text


def _another_process() -> ModuleType:
    """A second copy of the store module: the same file on disk, its own memory."""
    spec = importlib.util.find_spec("app.services.graph_rag.store")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _index_unrelated() -> None:
    """The ranker ignores a word found in half the texts or more, so add texts without it."""
    for other in ("Lunch is at noon.", "Parking is free.", "Rain is likely today."):
        store.index_document(str(uuid.uuid4()), other)


@pytest.fixture
def graph_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "graph.json"
    monkeypatch.setattr(settings, "graph_retrieval_enabled", True)
    monkeypatch.setattr(settings, "graph_store_path", str(path))
    store.reset_corpus()
    yield path
    store.reset_corpus()


async def _document(db_session, text: str, index=None) -> tuple[str, str]:
    """A stored document with one record, indexed the way the worker does it."""
    document_id, job_id, record_id = (str(uuid.uuid4()) for _ in range(3))
    db_session.add(
        Document(
            id=document_id,
            original_filename="d.pdf",
            stored_path=f"documents/{document_id}/d.pdf",
            mime_type="application/pdf",
            file_size_bytes=10,
            sha256_hash=uuid.uuid4().hex,
        )
    )
    db_session.add(ExtractionJob(id=job_id, document_id=document_id, status="completed"))
    db_session.add(
        ExtractedRecord(
            id=record_id,
            job_id=job_id,
            document_id=document_id,
            document_type="invoice",
            extracted_data={},
            confidence_score=0.9,
            raw_text=text,
        )
    )
    await db_session.commit()
    if index is not None:
        index(record_id, text)
    return document_id, record_id


async def _delete(client, document_id: str):
    return await client.delete(f"/api/v1/documents/{document_id}")


async def _exists(db_session, document_id: str) -> bool:
    row = await db_session.execute(select(Document.id).where(Document.id == document_id))
    return row.first() is not None


async def test_a_deleted_record_takes_no_search_slot(client, db_session, graph_file):
    gone, _ = await _document(
        db_session, "Initech signed the lease today with Initech", store.index_document
    )
    _, kept = await _document(db_session, "Globex signed the lease today", store.index_document)
    _index_unrelated()

    assert (await _delete(client, gone)).status_code == 204

    found = await client.get(
        "/api/v1/records/search", params={"q": "Initech lease", "mode": "graph", "limit": 1}
    )
    assert [hit["record"]["id"] for hit in found.json()] == [kept]
    assert "Initech" not in graph_file.read_text()


async def test_a_stale_copy_does_not_bring_deleted_entries_back(client, db_session, graph_file):
    worker = _another_process()
    _index_unrelated()
    gone, _ = await _document(db_session, "Initech signed the lease.", worker.index_document)
    assert worker.search_graph("Initech")  # the worker now holds the entry in memory

    assert (await _delete(client, gone)).status_code == 204
    await _document(db_session, "Globex signed the lease.", worker.index_document)

    assert "Initech" not in graph_file.read_text()
    assert "Globex" in graph_file.read_text()


async def test_a_search_sees_what_another_process_removed(client, db_session, graph_file):
    other_api = _another_process()
    _index_unrelated()
    gone, record_id = await _document(db_session, "Initech signed the lease.", store.index_document)
    assert [hit.doc_id for hit in other_api.search_graph("Initech")] == [record_id]

    assert (await _delete(client, gone)).status_code == 204

    assert other_api.search_graph("Initech") == []


async def test_a_second_writer_waits_for_the_first(graph_file, monkeypatch):
    first, second = _another_process(), _another_process()
    saving, go_on = threading.Event(), threading.Event()
    save = first._save_to_disk

    def slow_save(kg):
        saving.set()
        assert go_on.wait(5)
        save(kg)

    monkeypatch.setattr(first, "_save_to_disk", slow_save)
    one = threading.Thread(target=first.index_document, args=("one", "Initech signed."))
    two = threading.Thread(target=second.index_document, args=("two", "Globex signed."))
    one.start()
    assert saving.wait(5)
    two.start()
    two.join(0.3)
    go_on.set()
    one.join(5)
    two.join(5)

    chunks = KnowledgeGraph.from_json(graph_file.read_text()).chunks.values()
    assert {chunk.doc_id for chunk in chunks} == {"one", "two"}


def test_removal_leaves_the_graph_the_remaining_documents_would_have_built():
    texts = {
        "gone": "INITECH Corporation hired John Smith in Boston. Acme Corporation stayed.",
        "kept": "Initech Corporation hired Jane Doe in Boston. " * 200,
        "also": "Acme Corporation hired John Smith.",
    }
    kg, expected = KnowledgeGraph(), KnowledgeGraph()
    for doc_id, text in texts.items():
        kg.add_document(doc_id, text, chunk_text(text))
        if doc_id != "gone":
            expected.add_document(doc_id, text, chunk_text(text))
    assert len(expected.chunks) > 2

    assert kg.remove_documents({"gone"}) is True

    assert kg.to_dict() == expected.to_dict()
    assert "INITECH" not in kg.to_json()


async def test_a_document_that_is_not_in_the_graph(client, db_session, graph_file):
    await _document(db_session, "Globex signed the lease.", store.index_document)
    unindexed, _ = await _document(db_session, "Initech signed the lease.")
    before = graph_file.read_bytes()

    assert (await _delete(client, unindexed)).status_code == 204

    assert graph_file.read_bytes() == before


async def test_a_missing_graph_file_is_not_created(client, db_session, graph_file):
    document_id, _ = await _document(db_session, "Initech signed the lease.")

    assert (await _delete(client, document_id)).status_code == 204

    assert not graph_file.exists()


async def test_a_corrupt_graph_file_refuses_the_delete(client, db_session, graph_file, caplog):
    document_id, _ = await _document(db_session, "Initech signed the lease.", store.index_document)
    good = graph_file.read_text()
    graph_file.write_text(good[: len(good) // 2])

    with caplog.at_level(logging.ERROR):
        response = await _delete(client, document_id)

    assert response.status_code == 503
    assert await _exists(db_session, document_id)
    assert graph_file.read_text() == good[: len(good) // 2]
    assert document_id in caplog.text

    graph_file.write_text(good)
    assert (await _delete(client, document_id)).status_code == 204
    assert "Initech" not in graph_file.read_text()


async def test_a_failed_save_keeps_the_document_and_can_be_retried(
    client, db_session, graph_file, monkeypatch
):
    _index_unrelated()
    document_id, record_id = await _document(
        db_session, "Initech signed the lease.", store.index_document
    )
    before = graph_file.read_bytes()

    def full_disk(*args):
        raise OSError("No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr("os.replace", full_disk)
        assert (await _delete(client, document_id)).status_code == 503

    assert await _exists(db_session, document_id)
    assert graph_file.read_bytes() == before
    assert list(graph_file.parent.glob("*.tmp")) == []
    assert [hit.doc_id for hit in store.search_graph("Initech")] == [record_id]

    assert (await _delete(client, document_id)).status_code == 204
    assert "Initech" not in graph_file.read_text()


async def test_text_indexed_before_the_flag_was_turned_off_is_removed(
    client, db_session, graph_file, monkeypatch
):
    document_id, _ = await _document(db_session, "Initech signed the lease.", store.index_document)
    monkeypatch.setattr(settings, "graph_retrieval_enabled", False)

    assert (await _delete(client, document_id)).status_code == 204

    assert "Initech" not in graph_file.read_text()


async def test_with_the_flag_off_and_no_graph_nothing_is_written(
    client, db_session, graph_file, monkeypatch
):
    monkeypatch.setattr(settings, "graph_retrieval_enabled", False)
    document_id, _ = await _document(db_session, "Initech signed the lease.")

    assert (await _delete(client, document_id)).status_code == 204

    assert list(graph_file.parent.iterdir()) == []


def test_a_graph_put_in_memory_is_the_one_searched(graph_file):
    _another_process().index_document("on-disk", "Globex signed the lease")
    injected = KnowledgeGraph()
    for doc_id, text in (("held", "Initech report"), ("a", "Lunch"), ("b", "Parking")):
        injected.add_document(doc_id, text, [text])

    store.reset_corpus(injected)

    assert [hit.doc_id for hit in store.search_graph("Initech")] == ["held"]


@pytest.mark.parametrize("damage", ["unreadable", "corrupt"])
def test_indexing_never_replaces_a_graph_it_could_not_read(graph_file, monkeypatch, damage):
    store.index_document("one", "Initech signed the lease.")
    if damage == "corrupt":
        graph_file.write_text(graph_file.read_text()[:-20])
    before = graph_file.read_bytes()

    def no_read(*args, **kwargs):
        raise OSError("Too many open files")

    with monkeypatch.context() as broken:
        if damage == "unreadable":
            broken.setattr(Path, "read_text", no_read)
        with pytest.raises((OSError, ValueError)):
            store.index_document("two", "Globex signed the lease.")

    assert graph_file.read_bytes() == before


def test_a_search_does_not_wait_for_a_delete(graph_file, monkeypatch):
    store.index_document("one", "Initech signed the lease.")
    store.index_document("two", "Globex signed the lease.")
    saving, go_on, searched = threading.Event(), threading.Event(), threading.Event()
    save = store._save_to_disk

    def slow_save(kg):
        saving.set()
        assert go_on.wait(10)
        save(kg)

    def search():
        store.search_graph("Initech")
        searched.set()

    monkeypatch.setattr(store, "_save_to_disk", slow_save)
    deleting = threading.Thread(target=store.remove_documents, args=(["one"],))
    searching = threading.Thread(target=search)
    deleting.start()
    try:
        assert saving.wait(5)
        searching.start()
        assert searched.wait(2)
    finally:
        go_on.set()
        deleting.join(5)
        searching.join(5)

    assert [chunk.doc_id for chunk in store.get_corpus().chunks.values()] == ["two"]
