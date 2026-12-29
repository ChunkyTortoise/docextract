"""One lock per extraction job, held for as long as a worker runs it.

It is a PostgreSQL session advisory lock, not a row lock, so the worker can commit each stage
and leave the job row free for a cancel. The server drops it when the worker's connection ends,
so a dead worker blocks nobody. A connection pooler in transaction mode (PgBouncer) would break
it: the lock belongs to a server session, and such a pooler shares those between clients.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.sql.elements import ColumnElement

logger = logging.getLogger(__name__)

# A connection that does not answer the unlock in this time is closed instead.
_UNLOCK_SECONDS = 5


def _key(job_id: object) -> ColumnElement[int]:
    return func.hashtextextended(f"extraction_job:{uuid.UUID(str(job_id))}", 0)


def _is_postgresql(db: AsyncSession) -> bool:
    """SQLite, used by most tests, has no advisory locks."""
    bind: Any = db.bind
    return bool(bind.dialect.name == "postgresql")


class JobLock:
    """The worker's side: wait for the lock, then hold it on a connection of its own."""

    def __init__(self, db: AsyncSession, job_id: str) -> None:
        self._db = db
        self._job_id = job_id
        self._conn: AsyncConnection | None = None

    async def acquire(self) -> None:
        """Wait until no other worker runs this job."""
        if not _is_postgresql(self._db):
            return
        engine: Any = self._db.bind
        conn: AsyncConnection = await engine.connect()
        self._conn = conn
        # AUTOCOMMIT, so that holding the lock does not hold a transaction open.
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(select(func.pg_advisory_lock(_key(self._job_id))))

    async def release(self) -> None:
        """Free the lock. A problem here is only logged: the job's result already stands."""
        conn, self._conn = self._conn, None
        if conn is None:
            return
        unlocked = False
        try:
            answer = await asyncio.wait_for(
                conn.execute(select(func.pg_advisory_unlock(_key(self._job_id)))),
                timeout=_UNLOCK_SECONDS,
            )
            unlocked = bool(answer.scalar())
        except Exception as exc:
            logger.warning("Could not unlock job %s, closing its connection: %r", self._job_id, exc)
        finally:
            try:
                if not unlocked:
                    # Back in the pool, this connection would keep the lock.
                    await conn.invalidate()
                await conn.close()
            except Exception as exc:
                logger.warning("Could not close the lock connection: %r", exc)


async def job_is_running(db: AsyncSession, job_id: object) -> bool:
    """Whether a worker holds the job now. If not, none can start it before *db* commits."""
    if not _is_postgresql(db):
        return False
    free = await db.execute(select(func.pg_try_advisory_xact_lock(_key(job_id))))
    return not free.scalar_one()
