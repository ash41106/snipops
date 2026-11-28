"""PostgreSQL row-level security: one tenant can never see or change another tenant's rows.

Every query here deliberately has NO ``org_id`` filter, so only the database policies protect the data.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from app.db.models import TENANT_TABLES, AuditLog, Base, CloudAccount, User
from app.db.session import get_db, tenant_session
from app.db.system import find_user_by_email
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from .conftest import OWNER_URL, register

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not OWNER_URL, reason="set SNIPOPS_TEST_POSTGRES_URL to run PostgreSQL tests"),
]

ALL_TABLES = ("organizations", *TENANT_TABLES)


def _account(org_id: uuid.UUID, name: str) -> CloudAccount:
    return CloudAccount(
        org_id=org_id,
        display_name=name,
        account_id="123456789012",
        role_arn="arn:aws:iam::123456789012:role/x",
        external_id="e",
    )


async def _two_tenants(client: httpx.AsyncClient) -> tuple[dict[str, Any], dict[str, Any]]:
    a, b = await register(client, org="Alpha"), await register(client, org="Bravo")
    for tenant, name in ((a, "alpha-aws"), (b, "bravo-aws")):
        org_id = uuid.UUID(tenant["org"]["id"])
        async with tenant_session(org_id) as s:
            s.add(_account(org_id, name))
    return a, b


async def test_runtime_role_cannot_bypass_rls(client: httpx.AsyncClient) -> None:
    async with get_db().sessionmaker() as s:
        row = (
            await s.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"))
        ).one()
    assert tuple(row) == (False, False)


async def test_every_table_with_tenant_data_forces_rls(client: httpx.AsyncClient) -> None:
    # Catches a new table that has an org_id column but was never added to TENANT_TABLES.
    with_org = {t.name for t in Base.metadata.sorted_tables if "org_id" in t.columns}
    assert with_org <= set(TENANT_TABLES)
    async with get_db().sessionmaker() as s:
        rows = await s.execute(
            text("SELECT relname FROM pg_class WHERE relkind = 'r' AND relrowsecurity AND relforcerowsecurity")
        )
        forced = {r[0] for r in rows}
    assert set(ALL_TABLES) <= forced


async def test_without_a_tenant_context_nothing_is_visible(client: httpx.AsyncClient) -> None:
    await _two_tenants(client)
    async with get_db().sessionmaker() as s:
        for table in ALL_TABLES:
            assert await s.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table


async def test_tenant_reads_only_its_own_rows(client: httpx.AsyncClient) -> None:
    a, _ = await _two_tenants(client)
    async with tenant_session(uuid.UUID(a["org"]["id"])) as s:
        assert [c.display_name for c in (await s.scalars(select(CloudAccount))).all()] == ["alpha-aws"]
        assert [u.email for u in (await s.scalars(select(User))).all()] == [a["email"]]


async def test_tenant_cannot_change_another_tenants_rows(client: httpx.AsyncClient) -> None:
    a, b = await _two_tenants(client)
    a_id, b_id = uuid.UUID(a["org"]["id"]), uuid.UUID(b["org"]["id"])
    async with tenant_session(a_id) as s:
        changed = await s.execute(
            update(CloudAccount).where(CloudAccount.org_id == b_id).values(display_name="stolen")
        )
        removed = await s.execute(delete(CloudAccount).where(CloudAccount.org_id == b_id))
        assert (changed.rowcount, removed.rowcount) == (0, 0)
    async with tenant_session(b_id) as s:
        assert [c.display_name for c in (await s.scalars(select(CloudAccount))).all()] == ["bravo-aws"]


async def test_tenant_cannot_write_rows_into_another_tenant(client: httpx.AsyncClient) -> None:
    a, b = await _two_tenants(client)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(uuid.UUID(a["org"]["id"])) as s:
            s.add(_account(uuid.UUID(b["org"]["id"]), "planted"))


async def test_audit_log_is_append_only(client: httpx.AsyncClient) -> None:
    a, _ = await _two_tenants(client)
    with pytest.raises(DBAPIError, match="permission denied"):
        async with tenant_session(uuid.UUID(a["org"]["id"])) as s:
            await s.execute(delete(AuditLog))


async def test_login_lookup_works_across_tenants(client: httpx.AsyncClient) -> None:
    a, b = await _two_tenants(client)
    for tenant in (a, b):
        record = await find_user_by_email(tenant["email"])
        assert record is not None and str(record.org_id) == tenant["org"]["id"]
