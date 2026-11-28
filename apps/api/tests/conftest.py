"""API test harness: a throwaway SQLite database, inline task mode, httpx ASGI client."""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

_DB_DIR = Path(tempfile.mkdtemp(prefix="snipops-api-tests-"))
os.environ.update(
    {
        "SNIPOPS_DATABASE_URL": "sqlite+aiosqlite:///" + (_DB_DIR / "test.db").as_posix(),
        "SNIPOPS_TASK_MODE": "inline",
        "SNIPOPS_RATE_LIMIT_ENABLED": "false",
        "SNIPOPS_RUN_MIGRATIONS_ON_STARTUP": "false",
        "SNIPOPS_GITHUB_WEBHOOK_SECRET": "test-webhook-secret",
        "SNIPOPS_JWT_SECRET": "test-jwt-secret-" + "x" * 40,
        "SNIPOPS_SANDBOX_ROOT": str(_DB_DIR / "sandbox"),
    }
)
for _var in ("ANTHROPIC_API_KEY", "SNIPOPS_ANTHROPIC_API_KEY", "SNIPOPS_GITHUB_APP_ID", "SNIPOPS_GITHUB_APP_PRIVATE_KEY"):
    os.environ.pop(_var, None)

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.db.migrate import upgrade_sync  # noqa: E402
from app.db.session import close_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.jobs import runner  # noqa: E402

upgrade_sync(get_settings().database_url)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    application = create_app(get_settings())
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c
    await runner.cancel_all()
    await close_db()


async def set_role(user_id: uuid.UUID, org_id: uuid.UUID, role: str) -> None:
    from sqlalchemy import update

    from app.db.models import User
    from app.db.session import tenant_session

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
