"""_persist_trace must not poison the caller's shared DB session (real SQLite, no model calls)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models.llm_trace import LLMTrace
from app.services.llm_tracer import _persist_trace


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(LLMTrace.__table__.create)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
    await engine.dispose()


async def _count(db: AsyncSession) -> int:
    return (await db.execute(select(func.count()).select_from(LLMTrace))).scalar_one()


@pytest.mark.asyncio
async def test_persist_trace_success_adds_row(session):
    await _persist_trace(session, {"model": "m", "operation": "op", "request_id": "r1"})
    assert await _count(session) == 1


@pytest.mark.asyncio
async def test_failed_flush_does_not_poison_session_or_drop_prior_work(session):
    prior = LLMTrace(id="prior", model="m", operation="op", retries=0, status="success")
    session.add(prior)
    await session.flush()

    # model=None violates NOT NULL, so the flush inside _persist_trace fails.
    await _persist_trace(session, {"model": None, "operation": "op"})

    # The session is still usable (no PendingRollbackError) and earlier work survived.
    assert await _count(session) == 1
    await _persist_trace(session, {"model": "m2", "operation": "op"})
    assert await _count(session) == 2


@pytest.mark.asyncio
async def test_trace_leaves_no_transaction_open_for_the_next_model_call(session):
    await _persist_trace(session, {"model": "m", "operation": "op"})
    assert not session.in_transaction()

    # model=None fails the insert, and must not leave one open either.
    await _persist_trace(session, {"model": None, "operation": "op"})
    assert not session.in_transaction()
    assert await _count(session) == 1


@pytest.mark.asyncio
async def test_trace_does_not_commit_the_callers_transaction(session):
    session.add(LLMTrace(id="callers", model="m", operation="op", retries=0, status="success"))
    await session.flush()

    await _persist_trace(session, {"model": "m", "operation": "op"})

    await session.rollback()
    assert await _count(session) == 0


@pytest.mark.asyncio
async def test_a_trace_that_cannot_be_committed_is_dropped(session, monkeypatch):
    """The model call is paid for by now, so its answer must reach the caller."""

    async def broken_commit():
        raise ConnectionError("database went away")

    with monkeypatch.context() as patched:
        patched.setattr(session, "commit", broken_commit)
        await _persist_trace(session, {"model": "m", "operation": "op"})

    # No count here: on SQLite the end of the savepoint already stores the row.
    assert not session.in_transaction()
    await _persist_trace(session, {"model": "next", "operation": "op"})
    models = (await session.execute(select(LLMTrace.model))).scalars().all()
    assert "next" in models, "the session must still work"
