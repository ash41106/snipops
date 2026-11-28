"""Async engine/session management and the tenant-scoped session.

Every tenant query ALSO filters ``org_id`` explicitly; on PostgreSQL ``tenant_session`` additionally
sets ``app.current_org_id`` (transaction-local) so row-level security enforces isolation.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        parsed = make_url(url)
        self.is_postgres = parsed.get_backend_name() == "postgresql"
        self.is_sqlite = parsed.get_backend_name() == "sqlite"
        kwargs: dict[str, Any] = {}
        if self.is_sqlite:
            if parsed.database and parsed.database != ":memory:":
                Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
            kwargs["connect_args"] = {"timeout": 30}
        else:
            kwargs.update(pool_pre_ping=True, pool_size=10, max_overflow=20)
        self.engine: AsyncEngine = create_async_engine(url, **kwargs)
        if self.is_sqlite:

            @event.listens_for(self.engine.sync_engine, "connect")
            def _pragmas(dbapi_conn: Any, _: Any) -> None:
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=30000")
                cur.close()

        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def dispose(self) -> None:
        await self.engine.dispose()


_db: Database | None = None


def init_db(url: str) -> Database:
    global _db
    _db = Database(url)
    return _db


def get_db() -> Database:
    if _db is None:
        from app.core.config import get_settings

        init_db(get_settings().database_url)
    assert _db is not None
    return _db


async def close_db() -> None:
    global _db
    if _db is not None:
        await _db.dispose()
        _db = None


@asynccontextmanager
async def tenant_session(org_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """A transaction bound to one tenant. Commits on success, rolls back on error."""
    db = get_db()
    async with db.sessionmaker() as session, session.begin():
        if db.is_postgres:
            await session.execute(
                text("SELECT set_config('app.current_org_id', :org, true)"), {"org": str(org_id)}
            )
        yield session


@asynccontextmanager
async def system_session() -> AsyncIterator[AsyncSession]:
    """A session with no tenant context. Use ONLY with the SECURITY DEFINER helpers in ``system.py``."""
    async with get_db().sessionmaker() as session, session.begin():
        yield session
