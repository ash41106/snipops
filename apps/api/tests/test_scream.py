from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from app.db.models import AuditLog, CloudAccount, CloudResource, RemediationPR, WasteFinding
from app.db.session import tenant_session
from app.services.common import now_utc
from sqlalchemy import select

from .conftest import register


async def _seed(org_id: str, address: str = "aws_instance.legacy") -> dict[str, Any]:
    oid = uuid.UUID(org_id)
    async with tenant_session(oid) as s:
        acct = CloudAccount(org_id=oid, provider="aws", display_name="prod", account_id="111122223333",
                            role_arn=f"arn:aws:iam::111122223333:role/S-{uuid.uuid4().hex[:6]}", external_id="e",
                            regions=["us-east-1"])
        s.add(acct)
        await s.flush()
        res = CloudResource(org_id=oid, cloud_account_id=acct.id, resource_arn=f"arn:i-{uuid.uuid4().hex[:8]}",
                            resource_id="i-0abc", name="legacy", resource_type="ec2_instance", region="us-east-1",
                            environment="prod", specs={"state": "running"}, monthly_cost_usd=70.0, last_seen_at=now_utc())
        s.add(res)
        await s.flush()
        f = WasteFinding(
            org_id=oid, resource_id=res.id, finding_key=f"i-0abc:zombie_ec2:{uuid.uuid4().hex[:4]}",
            finding_type="zombie_ec2", workload_class="DEAD", current_monthly_usd=70.0, projected_monthly_usd=0.0,
            monthly_savings_usd=70.0,
            recommended_action={"action": "teardown", "summary": "remove", "rationale": "dead", "automatable": True,
                                "destructive": True},
            safety_score=0.95, safety_breakdown=[], blast_radius_graph={"nodes": [], "edges": []}, status="open",
            iac_mapping={"mode": "terraform", "tier": 1, "resolver": "tfstate", "file_path": "main.tf", "line_start": 1,
                         "tf_address": address,
                         "patch_plan": [{"op": "remove_block", "file": "main.tf", "block_type": "resource",
                                         "block_labels": ["aws_instance", "legacy"]}]},
        )
        s.add(f)
        await s.flush()
        return {"oid": oid, "finding_id": str(f.id), "resource": res.id, "fid": f.id}


async def _stop_pr(ids: dict[str, Any], merged_days_ago: float, wait: int = 14) -> None:
    oid = ids["oid"]
    async with tenant_session(oid) as s:
        pr = RemediationPR(org_id=oid, finding_id=ids["fid"], repo_full_name="acme/infra", pr_number=9,
                           pr_url="u", branch_name="finops/scream-stop-i-0abc-20261201-000000", title="t",
                           hcl_diff="", rollback_script="", pr_state="merged",
                           merged_at=now_utc() - timedelta(days=merged_days_ago))
        s.add(pr)
        await s.flush()
        s.add(AuditLog(org_id=oid, actor_type="user", action="scream_test_started", target_id=str(pr.id),
                       meta={"wait_days": wait}))
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.status = "merged"


async def _resource(ids: dict[str, Any], state: str, seen_days_ago: float) -> None:
    async with tenant_session(ids["oid"]) as s:
        r = (await s.execute(select(CloudResource).where(CloudResource.id == ids["resource"]))).scalar_one()
        r.specs = {"state": state}
        r.last_seen_at = now_utc() - timedelta(days=seen_days_ago)


async def test_scream_test_lifecycle(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import findings as fr

    submitted: list[dict[str, Any]] = []

    async def fake_submit(kind: str, org: Any, user: Any, payload: dict[str, Any], **_: Any) -> uuid.UUID:
        submitted.append(payload)
        return uuid.uuid4()

    monkeypatch.setattr(fr.runner, "submit", fake_submit)
    session = await register(client)
    h = session["headers"]
    ids = await _seed(session["org"]["id"])
    url = f"/findings/{ids['finding_id']}/scream-test"

    assert (await client.get(url, headers=h)).json()["stage"] == "available"
    assert (await client.post(url + "/finish", headers=h)).status_code == 409
    resp = await client.post(url, json={"wait_days": 21}, headers=h)
    assert resp.status_code == 200, resp.text
    assert submitted[-1]["scream"] == {"stage": "stop", "wait_days": 21}
    assert (await client.post(url, json={"wait_days": 1}, headers=h)).status_code == 422

    await _stop_pr(ids, merged_days_ago=2)
    await _resource(ids, "stopped", seen_days_ago=0)
    st = (await client.get(url, headers=h)).json()
    assert st["stage"] == "waiting" and st["wait_days"] == 14
    assert (await client.post(url, headers=h)).status_code == 409  # already running

    await _stop_pr(ids, merged_days_ago=20)
    await _resource(ids, "stopped", seen_days_ago=10)
    assert (await client.get(url, headers=h)).json()["stage"] == "awaiting_scan"
    await _resource(ids, "running", seen_days_ago=0)
    assert (await client.get(url, headers=h)).json()["stage"] == "screamed"
    await _resource(ids, "stopped", seen_days_ago=0)
    assert (await client.get(url, headers=h)).json()["stage"] == "ready"
    resp = await client.post(url + "/finish", headers=h)
    assert resp.status_code == 200, resp.text
    assert submitted[-1]["scream"]["stage"] == "finish" and submitted[-1]["scream"]["stopped_at"]
    assert submitted[-1]["scream"]["simulated"] is False  # a live merge: the stop block must be in the repo


async def test_scream_test_unavailable_inside_modules(client: httpx.AsyncClient) -> None:
    session = await register(client)
    ids = await _seed(session["org"]["id"], address="module.app.aws_instance.legacy")
    url = f"/findings/{ids['finding_id']}/scream-test"
    st = (await client.get(url, headers=session["headers"])).json()
    assert st["stage"] == "unavailable" and "module" in st["reason"]
    assert (await client.post(url, headers=session["headers"])).status_code == 409


async def test_demo_scream_test_skips_the_wait(client: httpx.AsyncClient) -> None:
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    await _stop_pr(ids, merged_days_ago=0.01)
    async with tenant_session(ids["oid"]) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.finding_id == ids["fid"]))).scalar_one()
        pr.pr_state = "simulated_merged"
    await _resource(ids, "stopped", seen_days_ago=0)
    st = (await client.get(f"/findings/{ids['finding_id']}/scream-test", headers=session["headers"])).json()
    assert st["stage"] == "ready"


async def _ready(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], str, dict[str, str]]:
    from app.routers import findings as fr

    async def fake_submit(*_: Any, **__: Any) -> uuid.UUID:
        return uuid.uuid4()

    monkeypatch.setattr(fr.runner, "submit", fake_submit)
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    await _stop_pr(ids, merged_days_ago=20)
    await _resource(ids, "stopped", seen_days_ago=0)
    url = f"/findings/{ids['finding_id']}/scream-test"
    assert (await client.get(url, headers=session["headers"])).json()["stage"] == "ready"
    return ids, url, session["headers"]


async def test_scream_finish_rechecks_protected_tag(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    ids, url, h = await _ready(client, monkeypatch)
    async with tenant_session(ids["oid"]) as s:
        r = (await s.execute(select(CloudResource).where(CloudResource.id == ids["resource"]))).scalar_one()
        r.tags = {"finops-ignore": "true"}
    st = (await client.get(url, headers=h)).json()
    # The running test stays visible (supported is a start-time answer) with a warning to back out.
    assert st["stage"] == "blocked" and st["supported"] and st["stop_pr_id"]
    assert "protected" in st["guard_warning"] and "Revert the stop PR" in st["guard_warning"]
    resp = await client.post(url + "/finish", headers=h)
    assert resp.status_code == 409


async def test_scream_finish_rechecks_safety_and_team_rules(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, url, h = await _ready(client, monkeypatch)
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.safety_score = 0.1
    assert (await client.post(url + "/finish", headers=h)).status_code == 409
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.safety_score = 0.95
        s.add(AuditLog(org_id=ids["oid"], actor_type="webhook", action="intent_rule_added", target_id=str(f.id),
                       meta={"rule": {"match": {"resource_id": "i-0abc"}, "verb": "keep", "reason": "DR box"}}))
    resp = await client.post(url + "/finish", headers=h)
    assert resp.status_code == 409 and "DR box" in resp.text


@pytest.mark.parametrize("status", ["blocked_safety", "ignored_by_policy", "dismissed"])
async def test_scream_unavailable_for_blocked_statuses(client: httpx.AsyncClient, status: str) -> None:
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.status = status
    url = f"/findings/{ids['finding_id']}/scream-test"
    st = (await client.get(url, headers=session["headers"])).json()
    assert st["stage"] == "unavailable" and not st["supported"] and status in st["reason"]
    assert (await client.post(url, headers=session["headers"])).status_code == 409


async def test_scream_unavailable_when_override_needed(client: httpx.AsyncClient) -> None:
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.safety_score = 0.2
    st = (await client.get(f"/findings/{ids['finding_id']}/scream-test", headers=session["headers"])).json()
    assert st["stage"] == "unavailable" and "safety gate" in st["reason"]


async def test_scream_finish_job_rechecks_guard(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.jobs import JobFailure
    from app.services.remediation import run_remediation_job

    ids, _url, _h = await _ready(client, monkeypatch)
    async with tenant_session(ids["oid"]) as s:
        r = (await s.execute(select(CloudResource).where(CloudResource.id == ids["resource"]))).scalar_one()
        r.tags = {"finops-ignore": "true"}

    class _Tracker:
        async def update(self, *_: Any, **__: Any) -> None:
            return None

    with pytest.raises(JobFailure, match="protected"):
        await run_remediation_job(ids["oid"], _Tracker(), {  # type: ignore[arg-type]
            "finding_id": ids["finding_id"], "user_id": None,
            "scream": {"stage": "finish", "wait_days": 14, "stopped_at": None}})


async def test_guard_mid_test_keeps_stage_and_warns(client: httpx.AsyncClient) -> None:
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    await _stop_pr(ids, merged_days_ago=2)
    await _resource(ids, "stopped", seen_days_ago=0)
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.safety_score = 0.1
    url = f"/findings/{ids['finding_id']}/scream-test"
    st = (await client.get(url, headers=session["headers"])).json()
    assert st["stage"] == "waiting" and st["supported"] and st["reason"] is None
    assert "safety gate" in st["guard_warning"]
    async with tenant_session(ids["oid"]) as s:
        f = (await s.execute(select(WasteFinding).where(WasteFinding.id == ids["fid"]))).scalar_one()
        f.safety_score = 0.95
    assert (await client.get(url, headers=session["headers"])).json()["guard_warning"] is None


async def test_concurrent_double_start_gives_one_job_and_a_409(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from app.routers import findings as fr
    from app.services.jobs import create_job

    created: list[uuid.UUID] = []

    async def queue_only(kind: str, org: Any, user: Any, payload: dict[str, Any], *, lock_key: str | None = None,
                         **_: Any) -> uuid.UUID:
        job_id = await create_job(org, kind, user, lock_key)  # takes the per-finding lock, never runs
        created.append(job_id)
        return job_id

    monkeypatch.setattr(fr.runner, "submit", queue_only)
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    url = f"/findings/{ids['finding_id']}/scream-test"
    a, b = await asyncio.gather(client.post(url, json={"wait_days": 14}, headers=session["headers"]),
                                client.post(url, json={"wait_days": 14}, headers=session["headers"]))
    assert sorted([a.status_code, b.status_code]) == [200, 409], (a.text, b.text)
    assert len(created) == 1


async def test_finish_rejected_after_mid_wait_keep_comment(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import hmac
    import json

    ids, url, h = await _ready(client, monkeypatch)
    repo = f"acme-{uuid.uuid4().hex[:6]}/infra"
    async with tenant_session(ids["oid"]) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.finding_id == ids["fid"]))).scalar_one()
        pr.repo_full_name = repo
    payload = {"action": "created", "issue": {"number": 9, "pull_request": {"url": "x"}},
               "comment": {"body": "/snipops keep batch box for month-end", "author_association": "MEMBER", "id": 77},
               "repository": {"full_name": repo}, "sender": {"login": "priya", "type": "User"}}
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
    resp = await client.post("/webhooks/github", content=body, headers={
        "X-Hub-Signature-256": sig, "X-GitHub-Event": "issue_comment", "Content-Type": "application/json",
        "X-GitHub-Delivery": uuid.uuid4().hex})
    assert resp.json()["status"] == "processed", resp.text
    st = (await client.get(url, headers=h)).json()
    assert st["stage"] == "blocked" and "month-end" in st["guard_warning"]
    fin = await client.post(url + "/finish", headers=h)
    assert fin.status_code == 409 and fin.json()["detail"]["code"] == "team_rule"


async def test_demo_scream_shows_the_screamed_path(client: httpx.AsyncClient) -> None:
    from app.db.models import Organization

    session = await register(client)
    ids = await _seed(session["org"]["id"])
    url = f"/findings/{ids['finding_id']}/scream-test"
    await _stop_pr(ids, merged_days_ago=0.01)
    await _resource(ids, "stopped", seen_days_ago=0)
    # Not a demo org: refused.
    assert (await client.post(url + "/demo-scream", headers=session["headers"])).status_code == 403
    async with tenant_session(ids["oid"]) as s:
        org = (await s.execute(select(Organization).where(Organization.id == ids["oid"]))).scalar_one()
        org.is_demo_mode = True
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.finding_id == ids["fid"]))).scalar_one()
        pr.pr_state = "simulated_merged"
    st = (await client.get(url, headers=session["headers"])).json()
    assert st["stage"] == "ready" and st["demo"] is True
    out = await client.post(url + "/demo-scream", headers=session["headers"])
    assert out.status_code == 200 and out.json()["stage"] == "screamed"
    assert (await client.get(url, headers=session["headers"])).json()["stage"] == "screamed"
    async with tenant_session(ids["oid"]) as s:
        from app.services.ledger import applied_changes

        assert (await applied_changes(s, ids["oid"]))["i-0abc"]["scream_stop"] is False


async def test_finish_marks_simulated_stop_merges(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import findings as fr

    submitted: list[dict[str, Any]] = []

    async def fake_submit(kind: str, org: Any, user: Any, payload: dict[str, Any], **_: Any) -> uuid.UUID:
        submitted.append(payload)
        return uuid.uuid4()

    monkeypatch.setattr(fr.runner, "submit", fake_submit)
    session = await register(client)
    ids = await _seed(session["org"]["id"])
    await _stop_pr(ids, merged_days_ago=0.01)
    async with tenant_session(ids["oid"]) as s:
        pr = (await s.execute(select(RemediationPR).where(RemediationPR.finding_id == ids["fid"]))).scalar_one()
        pr.pr_state = "simulated_merged"
    await _resource(ids, "stopped", seen_days_ago=0)
    resp = await client.post(f"/findings/{ids['finding_id']}/scream-test/finish", headers=session["headers"])
    assert resp.status_code == 200, resp.text
    assert submitted[-1]["scream"]["simulated"] is True
