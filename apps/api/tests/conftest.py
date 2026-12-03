"""API test harness: inline task mode and an httpx ASGI client.

The database is a throwaway SQLite file by default. With ``SNIPOPS_TEST_POSTGRES_URL`` (an owner /
superuser URL of a disposable database, whose ``public`` schema is WIPED) the same suite runs on
PostgreSQL as the restricted ``snipops_app`` role, so row-level security is enforced as in production.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

_DB_DIR = Path(tempfile.mkdtemp(prefix="snipops-api-tests-"))
OWNER_URL = os.environ.get("SNIPOPS_TEST_POSTGRES_URL")
APP_ROLE, APP_PASSWORD = "snipops_app", "snipops_app_test"


def _database_url() -> str:
    if not OWNER_URL:
        return "sqlite+aiosqlite:///" + (_DB_DIR / "test.db").as_posix()
    from sqlalchemy.engine import make_url

    url = make_url(OWNER_URL).set(username=APP_ROLE, password=APP_PASSWORD)
    return url.render_as_string(hide_password=False)


async def _reset_postgres(owner_url: str) -> None:
    """Empty schema plus the runtime role, mirroring ``infra/postgres/initdb/10-app-role.sh``."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(owner_url)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("GRANT USAGE ON SCHEMA public TO PUBLIC"))  # PostgreSQL default
        exists = await conn.scalar(text(f"SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}'"))
        verb = "ALTER" if exists else "CREATE"
        await conn.execute(
            text(f"{verb} ROLE {APP_ROLE} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{APP_PASSWORD}'")
        )
    await engine.dispose()

os.environ.update(
    {
        "SNIPOPS_DATABASE_URL": _database_url(),
        "SNIPOPS_TASK_MODE": "inline",
        "SNIPOPS_RATE_LIMIT_ENABLED": "false",
        "SNIPOPS_RUN_MIGRATIONS_ON_STARTUP": "false",
        "SNIPOPS_GITHUB_WEBHOOK_SECRET": "test-webhook-secret",
        "SNIPOPS_JWT_SECRET": "test-jwt-secret-" + "x" * 40,
        "SNIPOPS_ENCRYPTION_KEY": "dGVzdC1vbmx5LWVuY3J5cHRpb24ta2V5LTAxMjM0NTY=",
        "SNIPOPS_SANDBOX_ROOT": str(_DB_DIR / "sandbox"),
    }
)
for _var in ("ANTHROPIC_API_KEY", "SNIPOPS_ANTHROPIC_API_KEY"):
    os.environ.pop(_var, None)
# Empty, not removed: an unset variable would be filled from a developer's .env with real GitHub App credentials.
for _var in ("APP_ID", "APP_PRIVATE_KEY", "CLIENT_ID", "CLIENT_SECRET"):
    os.environ[f"SNIPOPS_GITHUB_{_var}"] = ""

import httpx  # noqa: E402
import pytest  # noqa: E402
from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.db.migrate import upgrade_sync  # noqa: E402
from app.db.session import close_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.jobs import runner  # noqa: E402

if OWNER_URL:
    asyncio.run(_reset_postgres(OWNER_URL))
upgrade_sync(OWNER_URL or get_settings().database_url)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    application = create_app(get_settings())
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c
    await runner.cancel_all()
    await close_db()


async def set_role(user_id: uuid.UUID, org_id: uuid.UUID, role: str) -> None:
    from app.db.models import User
    from app.db.session import tenant_session
    from sqlalchemy import update

    async with tenant_session(org_id) as s:
        await s.execute(update(User).where(User.id == user_id).values(role=role))


async def register(client: httpx.AsyncClient, *, org: str = "Tenant", role: str | None = None) -> dict[str, Any]:
    """Register a fresh org admin (optionally downgrade the role). Returns the Session + auth headers."""
    email = f"user-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post(
        "/auth/register",
        json={"org_name": org, "full_name": "Test User", "email": email, "password": "correct-horse-battery"},
    )
    assert resp.status_code == 200, resp.text
    session: dict[str, Any] = resp.json()
    if role and role != "admin":
        await set_role(uuid.UUID(session["user"]["id"]), uuid.UUID(session["org"]["id"]), role)
    client.cookies.clear()
    session["headers"] = {"Authorization": f"Bearer {session['access_token']}"}
    session["email"] = email
    return session
