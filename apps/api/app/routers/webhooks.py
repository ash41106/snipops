"""GitHub webhooks: HMAC-verified ``pull_request`` events drive PR state and savings verification."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from worker.providers.github_live import verify_webhook_signature

from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models import AuditLog, CloudResource, GitConnection, RemediationPR, WasteFinding
from app.db.session import tenant_session
from app.db.system import find_pr_by_repo_number
from app.services.common import add_audit, now_utc, shared_patch_findings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["webhooks"])

MAX_BODY_BYTES = 5 * 1024 * 1024


def _parse_ts(value: Any) -> datetime:
    if not value:
        return now_utc()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return now_utc()


@router.post("/webhooks/github")
async def github_webhook(request: Request) -> JSONResponse:
    secret = get_settings().github_webhook_secret
    if not secret:
        raise ApiError(503, "webhook_not_configured", "SNIPOPS_GITHUB_WEBHOOK_SECRET is not set")
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise ApiError(413, "payload_too_large", "Webhook payload too large")
    if not verify_webhook_signature(secret, body, request.headers.get("x-hub-signature-256")):
        raise ApiError(401, "invalid_signature", "X-Hub-Signature-256 verification failed")
    event = request.headers.get("x-github-event", "")
    delivery = request.headers.get("x-github-delivery")
    if event == "ping":
        return JSONResponse({"status": "ok", "event": "ping"})
    if event == "issue_comment":
        return await _issue_comment(body, delivery)
    if event != "pull_request":
        return JSONResponse({"status": "ignored", "reason": f"event {event!r} not handled"}, status_code=202)
    try:
        payload = json.loads(body)
        action = str(payload["action"])
        pr_payload = payload["pull_request"]
        number = int(pr_payload.get("number") or payload["number"])
        repo = str(payload["repository"]["full_name"])
        sender = (payload.get("sender") or {}).get("login")
        if not 0 < number < 2**31:
            raise ValueError("pull request number out of range")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ApiError(400, "invalid_payload", "Malformed pull_request payload") from exc

    ref = await find_pr_by_repo_number(repo, number)
    if ref is None:
        return JSONResponse({"status": "ignored", "reason": "not a SnipOps pull request"}, status_code=202)
    pr_id, org_id = ref
    new_state: str | None = None
    async with tenant_session(org_id) as s:
        pr = (
            await s.execute(select(RemediationPR).where(RemediationPR.id == pr_id, RemediationPR.org_id == org_id))
        ).scalar_one()
        finding = (
            await s.execute(
                select(WasteFinding).where(WasteFinding.id == pr.finding_id, WasteFinding.org_id == org_id)
            )
        ).scalar_one()
        if pr.pr_state.startswith("simulated"):  # demo sandbox PRs are not real GitHub PRs
            return JSONResponse({"status": "ignored", "reason": "simulated pull request"}, status_code=202)
        if action == "closed" and pr_payload.get("merged"):
            new_state = "merged"
            pr.pr_state = "merged"
            pr.merged_at = _parse_ts(pr_payload.get("merged_at"))
            pr.commit_sha = pr_payload.get("merge_commit_sha") or pr.commit_sha
            finding.status = "merged"
        elif action == "closed":
            new_state = "closed"
            pr.pr_state = "closed"
            if finding.status != "dismissed":  # a "/snipops keep" reply already dismissed it
                finding.status = "open"
        elif action == "reopened":
            new_state = "open"
            pr.pr_state = "open"
            pr.merged_at = None
            finding.status = "pr_created"
        if new_state is not None:
            # Findings that share this patch (count / for_each instances) follow the pull request that covers them.
            follow = {"merged": ("pr_created", "merged"), "closed": ("pr_created", "open"),
                      "open": ("open", "pr_created")}[new_state]
            for sib, _ in await shared_patch_findings(s, org_id, finding):
                if sib.status == follow[0]:
                    sib.status = follow[1]
            add_audit(
                s, org_id=org_id, actor_type="webhook", action=f"pr_{new_state}", target_id=str(pr_id),
                metadata={"repo": repo, "pr_number": number, "delivery": delivery,
                          "sender": sender},
            )
    if new_state == "merged":
        logger.info("PR %s merged; T+7d / T+30d verification scheduled by the ledger beat", pr_id)
    return JSONResponse({"status": "processed" if new_state else "ignored", "pr_id": str(pr_id), "pr_state": new_state})


_TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# Only findings that are still in flight may be stood down; merged/closed history is never rewritten.
_DISMISSABLE = frozenset({"open", "pr_created", "blocked_safety"})


async def _issue_comment(body: bytes, delivery: str | None) -> JSONResponse:
    """``/snipops keep|ignore <reason> [until YYYY-MM-DD]`` on a SnipOps PR: learn the rule, stand down,
    and answer in the thread with a counter-proposal."""
    from worker.safety.team_rules import counter_proposal, parse_command, rule_for_finding

    try:
        payload = json.loads(body)
        action = str(payload["action"])
        issue = payload["issue"]
        comment = payload["comment"]
        repo = str(payload["repository"]["full_name"])
        number = int(issue["number"])
        sender = payload.get("sender") or {}
    except (ValueError, KeyError, TypeError) as exc:
        raise ApiError(400, "invalid_payload", "Malformed issue_comment payload") from exc
    if action != "created" or not issue.get("pull_request") or str(sender.get("type")) == "Bot":
        return JSONResponse({"status": "ignored", "reason": "not a new human comment on a pull request"}, status_code=202)
    command = parse_command(str(comment.get("body") or ""))
    if command is None:
        return JSONResponse({"status": "ignored", "reason": "no /snipops command"}, status_code=202)
    ref = await find_pr_by_repo_number(repo, number)
    if ref is None:
        return JSONResponse({"status": "ignored", "reason": "not a SnipOps pull request"}, status_code=202)
    pr_id, org_id = ref
    author = sender.get("login")
    association = str(comment.get("author_association") or "").upper()
    comment_id = comment.get("id")
    if association not in _TRUSTED_ASSOCIATIONS:
        async with tenant_session(org_id) as s:
            add_audit(
                s, org_id=org_id, actor_type="webhook", action="intent_rule_skipped", target_id=str(pr_id),
                metadata={"reason": "untrusted_author", "author": author, "author_association": association,
                          "repo": repo, "pr_number": number, "delivery": delivery},
            )
        return JSONResponse({"status": "ignored", "reason": "commenter is not a repository owner, member or collaborator"},
                            status_code=202)
    async with tenant_session(org_id) as s:
        seen = (
            await s.execute(
                select(AuditLog.meta).where(
                    AuditLog.org_id == org_id, AuditLog.action.in_(["intent_rule_added", "intent_rule_rejected"])
                )
            )
        ).scalars().all()
        for meta in seen:
            if not isinstance(meta, dict):
                continue
            if (delivery and meta.get("delivery") == delivery) or (
                comment_id is not None and meta.get("comment_id") == comment_id
            ):
                return JSONResponse({"status": "ignored", "reason": "duplicate delivery"}, status_code=202)
        if command.get("error"):
            add_audit(
                s, org_id=org_id, actor_type="webhook", action="intent_rule_rejected", target_id=str(pr_id),
                metadata={"error": command["error"], "author": author, "repo": repo, "pr_number": number,
                          "delivery": delivery, "comment_id": comment_id},
            )
            git = (
                await s.execute(
                    select(GitConnection).where(GitConnection.org_id == org_id).order_by(GitConnection.created_at)
                )
            ).scalars().first()
            replied = await _reply(git, repo, number, (
                f"SnipOps did not save that rule: {command['error']} Nothing changed. Reply again with "
                f"`/snipops {command['verb']} <reason> until YYYY-MM-DD` (a future date) or without `until`."
            ))
            return JSONResponse({"status": "rejected", "error": command["error"], "replied": replied})
        pr = (
            await s.execute(select(RemediationPR).where(RemediationPR.id == pr_id, RemediationPR.org_id == org_id))
        ).scalar_one()
        finding = (
            await s.execute(select(WasteFinding).where(WasteFinding.id == pr.finding_id, WasteFinding.org_id == org_id))
        ).scalar_one()
        resource = (
            await s.execute(
                select(CloudResource).where(CloudResource.id == finding.resource_id, CloudResource.org_id == org_id)
            )
        ).scalar_one()
        mapping = finding.iac_mapping or {}
        rule = rule_for_finding(
            command, resource_id=resource.resource_id, tf_address=mapping.get("tf_address"),
            name=resource.name, author=author, source=f"{repo}#{number}",
        )
        if finding.status in _DISMISSABLE:
            finding.status = "dismissed"
            finding.dismissed_reason = f"Team rule ({command['verb']}): {command['reason']}"
        add_audit(
            s, org_id=org_id, actor_type="webhook", action="intent_rule_added", target_id=str(finding.id),
            metadata={"rule": rule, "repo": repo, "pr_number": number, "delivery": delivery,
                      "comment_id": comment_id},
        )
        reply = counter_proposal(
            {"recommended_action": finding.recommended_action, "resource_type": resource.resource_type,
             "monthly_savings_usd": float(finding.monthly_savings_usd or 0)},
            str(comment.get("body") or ""),
        )
        git = (
            await s.execute(select(GitConnection).where(GitConnection.org_id == org_id).order_by(GitConnection.created_at))
        ).scalars().first()
    replied = await _reply(git, repo, number, reply + "\n\nYou can close this pull request.")
    return JSONResponse({"status": "processed", "rule": rule, "replied": replied})


async def _reply(git: GitConnection | None, repo: str, number: int, text: str) -> bool:
    """Answer in the PR thread; a courtesy, so failures are logged, never raised."""
    if git is None:
        return False
    try:
        from worker.providers.factory import build_vcs_provider

        vcs = build_vcs_provider(git, get_settings())
        return bool(await vcs.comment_on_pr(repo, number, text))
    except Exception as exc:
        logger.warning("could not reply on %s#%s: %s", repo, number, exc)
        return False
