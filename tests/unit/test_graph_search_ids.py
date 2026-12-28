"""The graph store files text under record ids. The agent's search speaks document ids."""

from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.models.record import ExtractedRecord
from app.services.agentic_rag import _deduplicate
from app.services.graph_rag import store
from app.services.rag_tools import RagTools


@pytest.fixture
async def indexed(db_session, tmp_path, monkeypatch) -> dict[str, str]:
    """Six records, two of them about a lease, indexed the way the worker does it. Returns document id by name."""
    monkeypatch.setattr(settings, "graph_retrieval_enabled", True)
    monkeypatch.setattr(settings, "graph_store_path", str(tmp_path / "graph.json"))
    store.reset_corpus()
    documents = {}
    for name, text in (
        ("acme", "Acme Technologies signed the lease with John Smith in Boston."),
        ("globex", "Globex Corporation signed the lease with Jane Doe in Denver."),
        ("other", "Nothing here is about property."),
        ("another", "Rain is likely today."),
        ("third", "Lunch is at noon."),
        ("fourth", "Parking is free."),
    ):
        record_id, documents[name] = str(uuid.uuid4()), str(uuid.uuid4())
        db_session.add(
            ExtractedRecord(
                id=record_id,
                job_id=str(uuid.uuid4()),
                document_id=documents[name],
                document_type="invoice",
                extracted_data={},
                confidence_score=0.9,
                raw_text=text,
            )
        )
        store.index_document(record_id, text)
    await db_session.commit()
    yield documents
    store.reset_corpus()


async def test_a_scoped_search_finds_the_document_it_is_scoped_to(db_session, indexed):
    results = await RagTools(db=db_session).search_graph(
        "signed the lease", doc_ids=[indexed["globex"]]
    )

    assert [r.doc_id for r in results] == [indexed["globex"]]
    assert "Globex" in results[0].content


async def test_an_unscoped_search_names_documents_not_records(db_session, indexed):
    results = await RagTools(db=db_session).search_graph("signed the lease", top_k=2)

    assert {r.doc_id for r in results} == {indexed["acme"], indexed["globex"]}


async def test_text_of_a_deleted_record_is_not_returned(db_session, indexed):
    store.index_document(str(uuid.uuid4()), "Initech signed the lease in Austin.")

    results = await RagTools(db=db_session).search_graph("signed the lease", top_k=10)

    assert {r.doc_id for r in results} == {indexed["acme"], indexed["globex"]}
    assert not any("Initech" in r.content for r in results)


async def test_the_agent_keeps_the_first_chunk_of_every_document(db_session, indexed):
    results = await RagTools(db=db_session).search_graph("signed the lease", top_k=2)

    assert {r.doc_id for r in _deduplicate(results)} == {indexed["acme"], indexed["globex"]}
