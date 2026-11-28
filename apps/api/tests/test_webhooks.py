from __future__ import annotations

import hashlib
import hmac
import json
import uuid

import httpx
from sqlalchemy import select

from app.db.models import RemediationPR, WasteFinding
from app.db.session import tenant_session

from .conftest import register
from .test_rbac_tenancy import seed_finding

SECRET = b"test-webhook-secret"


def _signed(payload: dict[str, object], event: str = "pull_request") -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    headers = {"X-Hub-Signature-256": sig, "X-GitHub-Event": event, "Content-Type": "application/json",
               "X-GitHub-Delivery": uuid.uuid4().hex}
    return body, headers


async def test_rejects_bad_or_missing_signature(client: httpx.AsyncClient) -> None:
    body, headers = _signed({"zen": "hi"}, "ping")
    headers["X-Hub-Signature-256"] = "sha256=" + "0" * 64
    resp = await client.post("/webhooks/github", content=body, headers=headers)
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "invalid_signature"
    del headers["X-Hub-Signature-256"]
    assert (await client.post("/webhooks/github", content=body, headers=headers)).status_code == 401
    body2, good = _signed({"zen": "hi"}, "ping")
    tampered = await client.post("/webhooks/github", content=body2 + b" ", headers=good)
    assert tampered.status_code == 401


async def test_ping_and_unknown_pr(client: httpx.AsyncClient) -> None:
    body, headers = _signed({"zen": "hi"}, "ping")
    assert (await client.post("/webhooks/github", content=body, headers=headers)).json()["event"] == "ping"
    payload = {"action": "closed", "number": 999, "pull_request": {"number": 999, "merged": True},
               "repository": {"full_name": "nobody/nothing"}}
    body, headers = _signed(payload)
    resp = await client.post("/webhooks/github", content=body, headers=headers)
    assert resp.status_code == 202 and resp.json()["status"] == "ignored"


async def test_merge_event_updates_pr_and_finding(client: httpx.AsyncClient) -> None:
    session = await register(client)
    oid = uuid.UUID(session["org"]["id"])
    ids = await seed_finding(session["org"]["id"])
    repo = f"acme-{uuid.uuid4().hex[:6]}/infra"
    async with tenant_session(oid) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.org_id == oid))).scalar_one()
        pr.repo_full_name = repo
        finding = (await s.execute(select(WasteFinding).where(WasteFinding.org_id == oid))).scalar_one()
        finding.status = "pr_created"
    payload = {
        "action": "closed", "number": 7,
        "pull_request": {"number": 7, "merged": True, "merged_at": "2026-11-20T10:00:00Z",
                         "merge_commit_sha": "abc123"},
        "repository": {"full_name": repo}, "sender": {"login": "octocat"},
    }
    body, headers = _signed(payload)
    resp = await client.post("/webhooks/github", content=body, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["pr_state"] == "merged"
    pr_out = (await client.get(f"/prs/{ids['pr_id']}", headers=session["headers"])).json()
    assert pr_out["pr_state"] == "merged" and pr_out["merged_at"].startswith("2026-11-20T10:00")
    assert pr_out["commit_sha"] == "abc123"
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["status"] == "merged"
    logs = (await client.get("/audit-logs?action=pr_merged", headers=session["headers"])).json()
    assert logs["items"][0]["actor_type"] == "webhook"
    assert logs["items"][0]["metadata"]["sender"] == "octocat"
