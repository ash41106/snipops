"""Long-lived API tokens for CI (cost gate) and coding agents (MCP).

Tokens are signed JWTs with ``kind = "api"``; only their id (``jti``) and metadata are recorded, in the
audit log (``api_token_created`` / ``api_token_revoked``), so no new table is needed and the secret is
shown exactly once.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select

from app.db.models import AuditLog
from app.db.session import tenant_session


async def is_revoked(org_id: uuid.UUID, jti: str | None) -> bool:
    if not jti:
        return True
    async with tenant_session(org_id) as s:
        hit = (
            await s.execute(
                select(AuditLog.id).where(
                    AuditLog.org_id == org_id, AuditLog.action == "api_token_revoked", AuditLog.target_id == jti
                ).limit(1)
            )
        ).scalar_one_or_none()
    return hit is not None


async def list_tokens(s: Any, org_id: uuid.UUID, owner_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """Tokens of the org; with ``owner_id`` only the ones that user created."""
    rows = (
        await s.execute(
            select(AuditLog).where(
                AuditLog.org_id == org_id, AuditLog.action.in_(["api_token_created", "api_token_revoked"])
            ).order_by(AuditLog.created_at)
        )
    ).scalars().all()
    revoked = {r.target_id for r in rows if r.action == "api_token_revoked"}
    out = []
    for r in rows:
        if r.action != "api_token_created":
            continue
        if owner_id is not None and r.actor_user_id != owner_id:
            continue
        m = r.meta or {}
        out.append({"id": r.target_id, "name": m.get("name"), "role": m.get("role"), "expires_at": m.get("expires_at"),
                    "created_at": r.created_at.isoformat(),
                    "created_by": str(r.actor_user_id) if r.actor_user_id else None, "revoked": r.target_id in revoked})
    return out
