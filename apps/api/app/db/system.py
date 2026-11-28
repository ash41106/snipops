"""Cross-tenant lookups.

On PostgreSQL these call SECURITY DEFINER functions (the only way to see across tenants under FORCE RLS);
on SQLite they are plain queries. Nothing else may query without a tenant context.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, text

from app.db.models import CloudAccount, Organization, RemediationPR, User
from app.db.session import get_db, system_session


@dataclass(frozen=True)
class UserRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    email: str
    password_hash: str | None
    full_name: str
    role: str


async def find_user_by_email(email: str) -> UserRecord | None:
    email = email.strip().lower()
    async with system_session() as s:
        if get_db().is_postgres:
            row = (
                await s.execute(
                    text(
                        "SELECT id, org_id, email, password_hash, full_name, role "
                        "FROM snipops_login_lookup(:e)"
                    ),
                    {"e": email},
                )
            ).first()
            if row is None:
                return None
            return UserRecord(*row)
        user = (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            return None
        return UserRecord(user.id, user.org_id, user.email, user.password_hash, user.full_name, user.role)


async def find_pr_by_repo_number(repo_full_name: str, pr_number: int) -> tuple[uuid.UUID, uuid.UUID] | None:
    """Return ``(pr_id, org_id)`` for a webhook delivery."""
    async with system_session() as s:
        if get_db().is_postgres:
            row = (
                await s.execute(
                    text("SELECT id, org_id FROM snipops_pr_lookup(:r, :n)"),
                    {"r": repo_full_name, "n": pr_number},
                )
            ).first()
        else:
            row = (
                await s.execute(
                    select(RemediationPR.id, RemediationPR.org_id).where(
                        RemediationPR.repo_full_name == repo_full_name, RemediationPR.pr_number == pr_number
                    )
                )
            ).first()
        return (row[0], row[1]) if row else None


async def list_cloud_account_refs() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """``[(org_id, cloud_account_id)]`` for scheduled scans."""
    async with system_session() as s:
        if get_db().is_postgres:
            rows = (await s.execute(text("SELECT org_id, id FROM snipops_list_cloud_accounts()"))).all()
        else:
            rows = (await s.execute(select(CloudAccount.org_id, CloudAccount.id))).all()
        return [(r[0], r[1]) for r in rows]


async def list_org_refs() -> list[tuple[uuid.UUID, bool, datetime | None]]:
    """``[(org_id, is_demo_mode, demo_expires_at)]``."""
    async with system_session() as s:
        if get_db().is_postgres:
            rows = (
                await s.execute(text("SELECT id, is_demo_mode, demo_expires_at FROM snipops_list_orgs()"))
            ).all()
        else:
            rows = (
                await s.execute(select(Organization.id, Organization.is_demo_mode, Organization.demo_expires_at))
            ).all()
        out: list[tuple[uuid.UUID, bool, datetime | None]] = []
        for oid, demo, exp in rows:
            if exp is not None and exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            out.append((oid, bool(demo), exp))
        return out


async def list_merged_pr_refs() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """``[(org_id, pr_id)]`` of merged (non-simulated) PRs that may be due for verification."""
    async with system_session() as s:
        if get_db().is_postgres:
            rows = (await s.execute(text("SELECT org_id, id FROM snipops_merged_prs()"))).all()
        else:
            rows = (
                await s.execute(select(RemediationPR.org_id, RemediationPR.id).where(RemediationPR.pr_state == "merged"))
            ).all()
        return [(r[0], r[1]) for r in rows]
