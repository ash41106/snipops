from __future__ import annotations

import hashlib
import hmac
import json
import uuid

import httpx
from app.db.models import RemediationPR, WasteFinding
from app.db.session import tenant_session
from sqlalchemy import select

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


async def test_snipops_keep_comment_learns_a_rule(client: httpx.AsyncClient) -> None:
    from app.services.scans import learned_team_rules

    session = await register(client)
    oid = uuid.UUID(session["org"]["id"])
    ids = await seed_finding(session["org"]["id"])
    repo = f"acme-{uuid.uuid4().hex[:6]}/infra"
    async with tenant_session(oid) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.org_id == oid))).scalar_one()
        pr.repo_full_name = repo
        number = pr.pr_number
        finding = (await s.execute(select(WasteFinding).where(WasteFinding.org_id == oid))).scalar_one()
        finding.status = "pr_created"

    def comment(text: str, sender_type: str = "User", association: str = "MEMBER",
                cid: int | None = None) -> dict[str, object]:
        return {
            "action": "created",
            "issue": {"number": number, "pull_request": {"url": "x"}},
            "comment": {"body": text, "author_association": association, "id": cid or uuid.uuid4().int % 10**9},
            "repository": {"full_name": repo},
            "sender": {"login": "priya", "type": sender_type},
        }

    body, headers = _signed(comment("looks fine to me"), "issue_comment")
    assert (await client.post("/webhooks/github", content=body, headers=headers)).json()["status"] == "ignored"
    body, headers = _signed(comment("/snipops keep warm for Diwali", "Bot"), "issue_comment")
    assert (await client.post("/webhooks/github", content=body, headers=headers)).json()["status"] == "ignored"

    body, headers = _signed(comment("Thanks, but\n/snipops keep warm for the Diwali sale until 2027-01-15"), "issue_comment")
    resp = await client.post("/webhooks/github", content=body, headers=headers)
    assert resp.status_code == 200, resp.text
    rule = resp.json()["rule"]
    assert rule["verb"] == "keep" and rule["until"] == "2027-01-15"
    assert rule["reason"] == "warm for the Diwali sale" and rule["author"] == "priya"
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["status"] == "dismissed" and "Diwali" in detail["dismissed_reason"]
    async with tenant_session(oid) as s:
        rules = await learned_team_rules(s, oid)
    assert [r["reason"] for r in rules] == ["warm for the Diwali sale"]

    # Closing the PR afterwards must not reopen the dismissed finding.
    close = {"action": "closed", "number": number, "pull_request": {"number": number, "merged": False},
             "repository": {"full_name": repo}, "sender": {"login": "priya"}}
    body, headers = _signed(close)
    assert (await client.post("/webhooks/github", content=body, headers=headers)).status_code == 200
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["status"] == "dismissed"


async def test_cost_gate_endpoint(client: httpx.AsyncClient) -> None:
    session = await register(client)
    plan = {"resource_changes": [
        {"address": "aws_ebs_volume.data", "type": "aws_ebs_volume", "mode": "managed",
         "change": {"actions": ["create"], "after": {"type": "gp2", "size": 50}}},
    ]}
    resp = await client.post("/cost-gate", json={"plan": plan, "pull_request": "acme/infra#1"},
                             headers=session["headers"])
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["suggestions"][0]["suggested"] == "gp3" and out["monthly_savings_usd"] > 0
    assert out["comment_markdown"].startswith("<!-- snipops-cost-gate -->")
    assert (await client.post("/cost-gate", json={"plan": plan})).status_code == 401


async def test_snipops_comment_trust_dedupe_and_status_guard(client: httpx.AsyncClient) -> None:
    from app.db.models import AuditLog
    from app.services.scans import learned_team_rules

    session = await register(client)
    oid = uuid.UUID(session["org"]["id"])
    ids = await seed_finding(session["org"]["id"])
    repo = f"acme-{uuid.uuid4().hex[:6]}/infra"
    async with tenant_session(oid) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.org_id == oid))).scalar_one()
        pr.repo_full_name = repo
        number = pr.pr_number
        finding = (await s.execute(select(WasteFinding).where(WasteFinding.org_id == oid))).scalar_one()
        finding.status = "merged"

    def comment(association: str, cid: int) -> dict[str, object]:
        return {"action": "created", "issue": {"number": number, "pull_request": {"url": "x"}},
                "comment": {"body": "/snipops keep needed for audit", "author_association": association, "id": cid},
                "repository": {"full_name": repo}, "sender": {"login": "mallory", "type": "User"}}

    # A drive-by commenter (NONE / CONTRIBUTOR) cannot teach rules.
    for assoc in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR"):
        body, headers = _signed(comment(assoc, 1), "issue_comment")
        resp = await client.post("/webhooks/github", content=body, headers=headers)
        assert resp.json()["status"] == "ignored"
    async with tenant_session(oid) as s:
        assert await learned_team_rules(s, oid) == []
        skips = (await s.execute(select(AuditLog).where(AuditLog.org_id == oid,
                                                         AuditLog.action == "intent_rule_skipped"))).scalars().all()
        assert len(skips) == 3

    # A trusted collaborator learns a rule, but a merged finding is never rewritten to dismissed.
    body, headers = _signed(comment("COLLABORATOR", 42), "issue_comment")
    resp = await client.post("/webhooks/github", content=body, headers=headers)
    assert resp.json()["status"] == "processed"
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["status"] == "merged"

    # Redelivery (same delivery id) and a re-sent comment id do not add duplicate rules.
    assert (await client.post("/webhooks/github", content=body, headers=headers)).json()["status"] == "ignored"
    body2, headers2 = _signed(comment("OWNER", 42), "issue_comment")
    assert (await client.post("/webhooks/github", content=body2, headers=headers2)).json()["status"] == "ignored"
    async with tenant_session(oid) as s:
        assert len(await learned_team_rules(s, oid)) == 1


async def test_cost_gate_rejects_non_object_plans_and_survives_malformed_ones(client: httpx.AsyncClient) -> None:
    session = await register(client)
    h = session["headers"]
    for plan in ([], "plan", 5, None):
        resp = await client.post("/cost-gate", json={"plan": plan}, headers=h)
        assert resp.status_code == 422, resp.text
    junk = {"resource_changes": [None, {"address": 1}, {"address": "a.b", "type": "aws_instance", "change": []},
                                 {"address": "a.c", "type": "aws_ebs_volume",
                                  "change": {"actions": ["create"], "after": {"type": "gp2", "size": {"x": 1}}}}],
            "configuration": "nope"}
    resp = await client.post("/cost-gate", json={"plan": junk}, headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["suggestions"] == []


async def test_snipops_comment_with_bad_until_is_rejected(client: httpx.AsyncClient) -> None:
    from app.services.scans import learned_team_rules

    session = await register(client)
    oid = uuid.UUID(session["org"]["id"])
    ids = await seed_finding(session["org"]["id"])
    repo = f"acme-{uuid.uuid4().hex[:6]}/infra"
    async with tenant_session(oid) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.org_id == oid))).scalar_one()
        pr.repo_full_name = repo
        number = pr.pr_number
        finding = (await s.execute(select(WasteFinding).where(WasteFinding.org_id == oid))).scalar_one()
        finding.status = "pr_created"
    for i, text in enumerate(("/snipops keep x until 2027-02-30", "/snipops keep x until 2020-01-01")):
        payload = {"action": "created", "issue": {"number": number, "pull_request": {"url": "x"}},
                   "comment": {"body": text, "author_association": "MEMBER", "id": 900 + i},
                   "repository": {"full_name": repo}, "sender": {"login": "priya", "type": "User"}}
        body, headers = _signed(payload, "issue_comment")
        resp = await client.post("/webhooks/github", content=body, headers=headers)
        assert resp.status_code == 200 and resp.json()["status"] == "rejected"
        again = await client.post("/webhooks/github", content=body, headers=headers)  # redelivery
        assert again.json()["status"] == "ignored"
    async with tenant_session(oid) as s:
        assert await learned_team_rules(s, oid) == []
        from app.db.models import AuditLog

        rejected = (await s.execute(select(AuditLog).where(AuditLog.org_id == oid,
                                                           AuditLog.action == "intent_rule_rejected"))).scalars().all()
        assert len(rejected) == 2  # one per comment, none for the redeliveries
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["status"] == "pr_created"


async def test_cost_gate_rejects_oversized_plans(client: httpx.AsyncClient) -> None:
    from app.routers.costgate import MAX_BODY_BYTES

    session = await register(client)
    big = json.dumps({"plan": {"pad": "x" * (MAX_BODY_BYTES + 10)}}).encode()
    resp = await client.post("/cost-gate", content=big,
                             headers={**session["headers"], "Content-Type": "application/json"})
    assert resp.status_code == 413 and resp.json()["detail"]["code"] == "payload_too_large"
    bad = await client.post("/cost-gate", content=b"{not json", headers={**session["headers"],
                                                                          "Content-Type": "application/json"})
    assert bad.status_code == 422
