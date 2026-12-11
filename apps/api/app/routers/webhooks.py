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
from app.db.models import RemediationPR, WasteFinding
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
