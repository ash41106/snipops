"""Remediation orchestration (SPEC §8, CONTRACTS §2.7)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from worker.domain import (
    DiscoveredResource,
    EvaluatedFinding,
    IacMapping,
    PatchPreview,
    RemediationResult,
    ValidationReport,
)
from worker.providers.base import IVCSProvider
from worker.remediation.fs import rmtree_force
from worker.remediation.patch_runner import PatchRunnerError, run_patch_async
from worker.remediation.pr_builder import build_pr, generate_summary
from worker.remediation.rollback_gen import generate_rollback_script
from worker.remediation.tf_validator import validate_workspace

logger = logging.getLogger(__name__)

BOT_NAME = "snipops[bot]"
BOT_EMAIL = "bot@snipops.dev"
GIT_TIMEOUT_S = 60
_SNAP_RE = re.compile(r"\bsnap-[0-9a-f]+\b")
_AMI_RE = re.compile(r"\bami-[0-9a-f]+\b")


class RemediationError(RuntimeError):
    """Base class for remediation failures."""


class RemediationNotAllowedError(RemediationError):
    """The finding cannot be remediated by a PR (advisory, clickops, empty patch plan)."""


class RemediationPatchError(RemediationError):
    """hcl-patcher failed to apply the plan."""


class RemediationValidationError(RemediationError):
    """Sandboxed validation failed; carries the structured report."""

    def __init__(self, report: ValidationReport) -> None:
        failed = [s.name for s in report.steps if s.status == "failed"]
        super().__init__(f"validation failed: {', '.join(failed) or 'required checks did not pass'}")
        self.report = report


class RemediationGitError(RemediationError):
    """A git command failed."""


def sandbox_root() -> Path:
    override = os.environ.get("SNIPOPS_SANDBOX_ROOT")
    return Path(override) if override else Path(tempfile.gettempdir()) / "finops-sandbox"


def branch_name(resource_id: str, now: datetime) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", resource_id)
    return f"finops/remediate-{safe}-{now:%Y%m%d-%H%M%S}"


def _git_sync(args: list[str], cwd: Path, *, identity: bool = False) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if identity:
        env.update(
            GIT_AUTHOR_NAME=BOT_NAME, GIT_AUTHOR_EMAIL=BOT_EMAIL,
            GIT_COMMITTER_NAME=BOT_NAME, GIT_COMMITTER_EMAIL=BOT_EMAIL,
        )
    try:
        proc = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
            cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
            timeout=GIT_TIMEOUT_S, check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RemediationGitError(f"git {args[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        raise RemediationGitError(f"git {args[0]} failed: {proc.stderr.strip()[:500]}")
    return proc.stdout.strip()


async def _git(args: list[str], cwd: Path, *, identity: bool = False) -> str:
    return await asyncio.to_thread(_git_sync, args, cwd, identity=identity)


async def _clone(vcs: IVCSProvider, repo_full_name: str, base_branch: str, workspace: Path) -> Path:
    repo_dir = workspace / "repo"
    workspace.mkdir(parents=True, exist_ok=True)
    await vcs.clone_repo_ephemeral(repo_full_name, base_branch, str(repo_dir))
    return repo_dir


async def preview_patch(
    *, vcs: IVCSProvider, mapping: IacMapping, repo_full_name: str, base_branch: str
) -> PatchPreview:
    """Dry-run the patch plan against a throwaway clone and return the diff."""
    if mapping.mode != "terraform" or not mapping.patch_plan:
        return PatchPreview(success=False, error="no automatable patch plan for this finding")
    workspace = sandbox_root() / uuid.uuid4().hex
    try:
        repo_dir = await _clone(vcs, repo_full_name, base_branch, workspace)
        return await run_patch_async(mapping.patch_plan, repo_dir, dry_run=True)
    except PatchRunnerError as exc:
        return PatchPreview(success=False, error=f"{exc.code}: {exc}")
    finally:
        rmtree_force(workspace)


def _check_allowed(finding: EvaluatedFinding) -> None:
    action = finding.candidate.recommended_action
    mapping = finding.iac_mapping
    if not action.automatable:
        raise RemediationNotAllowedError(f"{action.action.value} is advisory/runbook only")
    if mapping.mode != "terraform":
        raise RemediationNotAllowedError("resource is not Terraform-managed (clickops)")
    if not mapping.patch_plan:
        raise RemediationNotAllowedError("no patch plan available")


async def remediate_finding(
    *,
    vcs: IVCSProvider,
    resource: DiscoveredResource,
    finding: EvaluatedFinding,
    repo_full_name: str,
    base_branch: str,
    now: datetime,
    actor_email: str | None = None,
    shared_with: list[dict[str, Any]] | None = None,
    scream: dict[str, Any] | None = None,
) -> RemediationResult:
    """``scream``: ``{"stage": "stop", "wait_days": n}`` or ``{"stage": "finish", "wait_days": n,
    "stopped_at": datetime | None}`` runs one stage of a scream test instead of the plain patch."""
    _check_allowed(finding)
    from worker.remediation import scream as st

    stage = (scream or {}).get("stage")
    if stage == "stop":
        ops = st.stop_plan(finding, wait_days=int(scream["wait_days"]), now=now)
        extra = [st.stop_section(wait_days=int(scream["wait_days"]), now=now)]
    elif stage == "finish":
        ops = st.finish_plan(finding)
        extra = []  # written after the base branch is checked (what the PR really removes)
    else:
        ops, extra = finding.iac_mapping.patch_plan, []
    workspace = sandbox_root() / uuid.uuid4().hex
    branch = branch_name(resource.resource_id, now)
    if stage:
        branch = branch.replace("finops/remediate-", st.BRANCH_PREFIX + stage + "-", 1)
    result: RemediationResult | None = None
    try:
        repo_dir = await _clone(vcs, repo_full_name, base_branch, workspace)
        await _git(["checkout", "-b", branch], repo_dir)
        if stage == "finish":
            try:
                ops, removes = st.drop_missing_state_block(ops, repo_dir, simulated=bool(scream.get("simulated")))
            except st.StopBlockMissingError as exc:
                raise RemediationNotAllowedError(str(exc)) from None
            extra = [st.finish_section(stopped_at=scream.get("stopped_at"), wait_days=int(scream["wait_days"]),
                                       removes_stop_block=removes)]

        try:
            patch = await run_patch_async(ops, repo_dir, dry_run=False)
        except PatchRunnerError as exc:
            raise RemediationPatchError(f"{exc.code}: {exc}") from exc
        if not patch.success:
            raise RemediationPatchError(patch.error or "patch failed")

        validation = await validate_workspace(repo_dir, patch.files_changed)
        if not validation.passed:
            raise RemediationValidationError(validation)

        action = finding.candidate.recommended_action
        summary_line = f"Stop {resource.name or resource.resource_id} for a scream test" if stage == "stop" else action.summary
        message = f"finops: {summary_line} ({resource.resource_id})\n\n{action.rationale}"
        if actor_email:
            message += f"\n\nRequested-by: {actor_email}"
        await _git(["add", "-A"], repo_dir)
        await _git(["commit", "-m", message], repo_dir, identity=True)
        commit_sha = await _git(["rev-parse", "HEAD"], repo_dir)

        facts = " ".join(action.pre_actions)
        snap = _SNAP_RE.search(facts)
        ami = _AMI_RE.search(facts)
        if stage == "stop":
            rollback = st.stop_rollback(resource.resource_id, resource.region, commit_sha)
        else:
            rollback = generate_rollback_script(
                finding=finding, resource=resource, commit_sha=commit_sha,
                snapshot_id=snap.group(0) if snap else None, ami_id=ami.group(0) if ami else None,
            )
        summary = await generate_summary(finding, resource)
        title, body = build_pr(
            finding, resource, unified_diff=patch.unified_diff, validation=validation,
            rollback_script=rollback, branch=branch, summary=summary, shared_with=shared_with,
            extra_sections=extra,
        )
        if stage == "stop":
            title = (f"finops: scream test, stop {resource.name or resource.resource_id} for "
                     f"{int(scream['wait_days'])} days ({title.rsplit('(', 1)[-1]}")
        pr = await vcs.create_pull_request(repo_full_name, branch, base_branch, title, body, str(repo_dir))
        state = "simulated_open" if pr.get("state") == "simulated_open" or pr.get("simulated") else "open"
        result = RemediationResult(
            branch_name=branch,
            base_branch=base_branch,
            commit_sha=commit_sha,
            unified_diff=patch.unified_diff,
            files_changed=patch.files_changed,
            validation=validation,
            rollback_script=rollback,
            pr_title=title,
            pr_body_markdown=body,
            pr_number=pr.get("number"),
            pr_url=pr.get("url"),
            pr_state=state,
        )
    finally:
        cleaned = rmtree_force(workspace)
        if not cleaned:
            logger.warning("sandbox workspace could not be fully removed")
    return result.model_copy(update={"workspace_cleaned": cleaned})
