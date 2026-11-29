"""Interactive demo: isolated per-visitor organization with the Acme Cloud Corp sandbox world."""

from __future__ import annotations

import re
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete

from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.core.security import hash_password_async
from app.db.models import (
    CloudAccount,
    CloudResource,
    GitConnection,
    Organization,
    OrgPolicy,
    User,
)
from app.db.session import tenant_session
from app.db.system import list_org_refs
from app.services.common import add_audit, now_utc
from app.services.jobs import SCAN_LOCK, JobTracker, runner

DEMO_ORG_NAME = "Acme Cloud Corp (Demo)"
DEMO_AWS_ACCOUNT_ID = "491325678104"
DEMO_REGIONS = ["us-east-1", "ap-south-1"]
DEMO_REPO = "acme-corp/infrastructure"


def new_external_id() -> str:
    return secrets.token_urlsafe(32)


def slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "org"
    return f"{base[:40]}-{secrets.token_hex(3)}"


async def create_demo_workspace(settings: Settings | None = None) -> tuple[User, Organization, uuid.UUID]:
    """Provision a fresh demo org and start its first scan. Returns ``(user, org, scan_job_id)``."""
    settings = settings or get_settings()
    if await active_demo_count() >= settings.demo_max_active:
        await cleanup_expired_demos()
        if await active_demo_count() >= settings.demo_max_active:
            raise ApiError(503, "demo_capacity", "The live demo is at capacity; please try again in a few minutes")
    org_id, user_id = uuid.uuid4(), uuid.uuid4()
    suffix = secrets.token_hex(5)
    org = Organization(
        id=org_id,
        name=DEMO_ORG_NAME,
        slug=f"acme-demo-{suffix}",
        is_demo_mode=True,
        billing_plan="savings_share",
        savings_share_pct=20.0,
        external_id=new_external_id(),
        demo_expires_at=now_utc() + timedelta(hours=settings.demo_ttl_hours),
    )
    user = User(
        id=user_id,
        org_id=org_id,
        email=f"demo-{suffix}@demo.snipops.dev",
        password_hash=await hash_password_async(secrets.token_urlsafe(24)),
        full_name="Demo Admin",
        role="admin",
    )
    async with tenant_session(org_id) as s:
        s.add(org)
        await s.flush()
        s.add(user)
        s.add(OrgPolicy(org_id=org_id))
        await s.flush()
        s.add(
            CloudAccount(
                org_id=org_id,
                provider="demo_aws",
                display_name="Acme Production (demo)",
                account_id=DEMO_AWS_ACCOUNT_ID,
                role_arn=f"arn:aws:iam::{DEMO_AWS_ACCOUNT_ID}:role/SnipOpsReadOnly",
                external_id=org.external_id or "",
                regions=list(DEMO_REGIONS),
                tf_state_bucket="acme-terraform-state",
                tf_state_prefix="",
            )
        )
        s.add(
            GitConnection(
                org_id=org_id,
                provider="demo_git",
                installation_id=1,
                repo_full_name=DEMO_REPO,
                default_branch="main",
                root_dir=".",
            )
        )
        add_audit(s, org_id=org_id, actor_user_id=user_id, action="demo_session_created", target_id=str(org_id))
    job_id = await runner.submit("scan", org_id, user_id, {}, lock_key=SCAN_LOCK)
    return user, org, job_id


async def run_reset_job(org_id: uuid.UUID, tracker: JobTracker, payload: dict[str, Any]) -> dict[str, Any]:
    """Wipe scan data / PRs / ledger for the demo org and run a fresh scan."""
    from app.services import scans

    await tracker.update("resetting", "running")
    async with tenant_session(org_id) as s:
        await s.execute(delete(CloudResource).where(CloudResource.org_id == org_id))  # cascades to findings/PRs/ledger
        add_audit(s, org_id=org_id, actor_type="system_worker", action="demo_reset")
    await tracker.update("resetting", "completed")
    return await scans.run_scan_job(org_id, tracker, {})


async def active_demo_count() -> int:
    now = now_utc()
    return sum(1 for _, is_demo, expires in await list_org_refs() if is_demo and (expires is None or expires > now))


async def cleanup_expired_demos() -> int:
    """Delete demo organizations past ``demo_expires_at`` (cascades to all tenant rows)."""
    now = now_utc()
    removed = 0
    for org_id, is_demo, expires in await list_org_refs():
        if is_demo and expires is not None and expires <= now:
            async with tenant_session(org_id) as s:
                await s.execute(delete(Organization).where(Organization.id == org_id))
            removed += 1
    return removed
