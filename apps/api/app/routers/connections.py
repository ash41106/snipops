"""Onboarding: AWS role templates, cloud accounts (live AssumeRole check) and GitHub connections."""

from __future__ import annotations

import logging
import uuid
from typing import Any, cast

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.errors import ApiError, conflict, not_found
from app.db.models import CloudAccount, GitConnection
from app.deps import Ctx, admin, engineer, viewer
from app.services import demo, github_oauth, onboarding
from app.services.common import add_audit, get_org
from app.services.serializers import cloud_account_out, git_connection_out

logger = logging.getLogger(__name__)
router = APIRouter(tags=["connections"])


async def _external_id(ctx: Ctx) -> str:
    async with ctx.tx() as s:
        org = await get_org(s, ctx.org_id)
        if not org.external_id:
            org.external_id = demo.new_external_id()
        return org.external_id


@router.get("/onboarding/aws-template")
async def aws_template(ctx: Ctx = engineer) -> dict[str, Any]:
    settings = get_settings()
    external_id = await _external_id(ctx)
    return {
        "external_id": external_id,
        "snipops_account_id": settings.snipops_aws_account_id,
        "role_name": onboarding.ROLE_NAME,
        "cloudformation_yaml": onboarding.cloudformation_yaml(settings, external_id=external_id),
        "terraform_hcl": onboarding.terraform_hcl(settings, external_id=external_id),
        "launch_stack_url": onboarding.launch_stack_url(settings, external_id=external_id),
    }


class CloudAccountBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    role_arn: str = Field(min_length=20, max_length=2048)
    regions: list[str] = Field(min_length=1, max_length=30)
    tf_state_bucket: str | None = Field(default=None, max_length=63)
    tf_state_prefix: str | None = Field(default=None, max_length=1024)

    @field_validator("regions")
    @classmethod
    def _regions(cls, value: list[str]) -> list[str]:
        return _clean_regions(value)


def _clean_regions(value: list[str]) -> list[str]:
    cleaned = list(dict.fromkeys(r.strip() for r in value if r.strip()))
    bad = [r for r in cleaned if not onboarding.REGION_RE.match(r)]
    if bad or not cleaned:
        raise ValueError(f"invalid AWS region(s): {', '.join(bad) or '(none)'}")
    return cleaned


class CloudAccountPatch(BaseModel):
    regions: list[str] = Field(min_length=1, max_length=30)

    @field_validator("regions")
    @classmethod
    def _regions(cls, value: list[str]) -> list[str]:
        return _clean_regions(value)


@router.post("/cloud-accounts", status_code=201)
async def create_cloud_account(body: CloudAccountBody, ctx: Ctx = admin) -> dict[str, Any]:
    role_arn = body.role_arn.strip()
    account_id = onboarding.account_id_from_role_arn(role_arn)
    if account_id is None:
        raise ApiError(422, "invalid_role_arn", "role_arn must look like arn:aws:iam::<12-digit-account>:role/<name>")
    external_id = await _external_id(ctx)
    async with ctx.tx() as s:
        dup = (
            await s.execute(
                select(CloudAccount.id).where(CloudAccount.org_id == ctx.org_id, CloudAccount.role_arn == role_arn)
            )
        ).scalars().first()
    if dup is not None:
        raise conflict("account_exists", "This role is already connected")
    check = await onboarding.verify_assume_role(role_arn, external_id, body.regions[0])
    if not check.ok:
        async with ctx.tx() as s:
            add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="cloud_account_verification_failed",
                      metadata={"role_arn": role_arn, "reason": (check.reason or "")[:300]})
        raise ApiError(422, "assume_role_failed", f"sts:AssumeRole failed: {check.reason}")
    if check.account_id and check.account_id != account_id:
        raise ApiError(422, "account_mismatch", f"Role resolved to account {check.account_id}, expected {account_id}")
    account = CloudAccount(
        org_id=ctx.org_id,
        provider="aws",
        display_name=body.display_name.strip(),
        account_id=account_id,
        role_arn=role_arn,
        external_id=external_id,
        regions=body.regions,
        tf_state_bucket=(body.tf_state_bucket or "").strip() or None,
        tf_state_prefix=(body.tf_state_prefix or "").strip(),
        status="connected",
    )
    async with ctx.tx() as s:
        s.add(account)
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="cloud_account_connected",
                  target_id=str(account.id), metadata={"account_id": account_id, "regions": body.regions})
    return cloud_account_out(account)


@router.get("/cloud-accounts")
async def list_cloud_accounts(ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        rows = list(
            (
                await s.execute(
                    select(CloudAccount).where(CloudAccount.org_id == ctx.org_id).order_by(CloudAccount.created_at)
                )
            ).scalars()
        )
    return {"items": [cloud_account_out(a) for a in rows], "total": len(rows)}


@router.patch("/cloud-accounts/{account_id}")
async def update_cloud_account(account_id: str, body: CloudAccountPatch, ctx: Ctx = admin) -> dict[str, Any]:
    try:
        aid = uuid.UUID(account_id)
    except ValueError as exc:
        raise not_found("cloud account") from exc
    async with ctx.tx() as s:
        account = (
            await s.execute(select(CloudAccount).where(CloudAccount.id == aid, CloudAccount.org_id == ctx.org_id))
        ).scalars().first()
        if account is None:
            raise not_found("cloud account")
        if account.provider != "aws":
            raise ApiError(409, "demo_account", "The demo account's regions are fixed")
        before = list(account.regions or [])
        account.regions = body.regions
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="cloud_account_updated",
                  target_id=str(aid), metadata={"regions_before": before, "regions": body.regions})
        out = cloud_account_out(account)
    return out


@router.delete("/cloud-accounts/{account_id}", status_code=204)
async def delete_cloud_account(account_id: str, ctx: Ctx = admin) -> Response:
    try:
        aid = uuid.UUID(account_id)
    except ValueError as exc:
        raise not_found("cloud account") from exc
    async with ctx.tx() as s:
        result = cast(
            CursorResult[Any],
            await s.execute(delete(CloudAccount).where(CloudAccount.id == aid, CloudAccount.org_id == ctx.org_id)),
        )
        if result.rowcount == 0:
            raise not_found("cloud account")
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="cloud_account_deleted", target_id=str(aid))
    return Response(status_code=204)


MAX_INSTALLATION_ID = 2**62


class GithubCallbackBody(BaseModel):
    installation_id: int = Field(gt=0, le=MAX_INSTALLATION_ID)
    # OAuth code GitHub appends to the redirect; proves the user can access the installation.
    code: str | None = Field(default=None, max_length=512)
    setup_action: str | None = Field(default=None, max_length=64)


class GitConnectionBody(BaseModel):
    installation_id: int = Field(gt=0, le=MAX_INSTALLATION_ID)
    # Returned by the callback above, valid for one organization and installation.
    grant: str | None = Field(default=None, max_length=2048)
    repo_full_name: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    default_branch: str | None = Field(default=None, max_length=255)
    root_dir: str | None = Field(default=None, max_length=500)


async def _installation_repos(settings: Settings, installation_id: int) -> list[dict[str, Any]]:
    from worker.providers.base import ProviderError
    from worker.providers.factory import build_github_app_provider

    try:
        provider = build_github_app_provider(settings, installation_id)
    except ValueError as exc:
        raise ApiError(503, "github_not_configured", str(exc)) from exc
    try:
        repos: list[dict[str, Any]] = await provider.list_installation_repositories(installation_id)  # type: ignore[attr-defined]
    except ProviderError as exc:
        raise ApiError(502, "github_error", f"GitHub rejected the installation: {exc}") from exc
    finally:
        await provider.aclose()  # type: ignore[attr-defined]
    return repos


@router.post("/git-connections/github/callback")
async def github_callback(body: GithubCallbackBody, ctx: Ctx = admin) -> dict[str, Any]:
    settings = get_settings()
    github_oauth.require_configured(settings)
    if not body.code or not await github_oauth.user_can_access_installation(settings, body.code, body.installation_id):
        async with ctx.tx() as s:
            add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="github_installation_rejected",
                      target_id=str(body.installation_id))
        raise ApiError(
            403, "installation_not_verified",
            "GitHub did not confirm that you can access this installation. Install the app from this page again.",
        )
    repos = await _installation_repos(settings, body.installation_id)
    async with ctx.tx() as s:
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="github_app_installed",
                  target_id=str(body.installation_id),
                  metadata={"setup_action": body.setup_action, "repositories": len(repos)})
    return {
        "installation_id": body.installation_id,
        "grant": github_oauth.issue_grant(settings, ctx.org_id, body.installation_id),
        "repositories": [
            {"full_name": r["full_name"], "default_branch": r.get("default_branch", "main"), "private": bool(r.get("private"))}
            for r in repos
        ],
    }


@router.post("/git-connections", status_code=201)
async def create_git_connection(body: GitConnectionBody, ctx: Ctx = admin) -> dict[str, Any]:
    settings = get_settings()
    github_oauth.require_configured(settings)
    github_oauth.check_grant(settings, body.grant or "", ctx.org_id, body.installation_id)
    repos = await _installation_repos(settings, body.installation_id)
    match = next((r for r in repos if r["full_name"].lower() == body.repo_full_name.lower()), None)
    if match is None:
        raise ApiError(422, "repo_not_accessible", f"The GitHub App installation cannot access {body.repo_full_name}")
    conn = GitConnection(
        org_id=ctx.org_id,
        provider="github",
        installation_id=body.installation_id,
        repo_full_name=match["full_name"],
        default_branch=(body.default_branch or match.get("default_branch") or "main").strip(),
        root_dir=(body.root_dir or ".").strip() or ".",
    )
    try:
        async with ctx.tx() as s:
            s.add(conn)
            await s.flush()
            add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="git_connection_created",
                      target_id=str(conn.id), metadata={"repo": conn.repo_full_name})
    except IntegrityError as exc:
        raise conflict("repo_exists", "This repository is already connected") from exc
    return git_connection_out(conn)


@router.get("/git-connections")
async def list_git_connections(ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        rows = list(
            (
                await s.execute(
                    select(GitConnection).where(GitConnection.org_id == ctx.org_id).order_by(GitConnection.created_at)
                )
            ).scalars()
        )
        total = (
            await s.execute(select(func.count(GitConnection.id)).where(GitConnection.org_id == ctx.org_id))
        ).scalar_one()
    return {"items": [git_connection_out(g) for g in rows], "total": int(total)}
