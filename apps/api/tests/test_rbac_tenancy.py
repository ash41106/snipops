from __future__ import annotations

import uuid
from typing import Any

import httpx
from app.db.models import CloudAccount, CloudResource, RemediationPR, WasteFinding
from app.db.session import tenant_session
from sqlalchemy import delete

from .conftest import register


async def seed_finding(org_id: str, *, savings: float = 120.0, safety: float = 0.95, with_pr: bool = True) -> dict[str, str]:
    """Insert an account, resource, finding and (optionally) an open PR for one tenant."""
    oid = uuid.UUID(org_id)
    async with tenant_session(oid) as s:
        acct = CloudAccount(
            org_id=oid, provider="aws", display_name="prod", account_id="111122223333",
            role_arn=f"arn:aws:iam::111122223333:role/SnipOps-{uuid.uuid4().hex[:6]}", external_id="ext",
            regions=["us-east-1"],
        )
        s.add(acct)
        await s.flush()
        res = CloudResource(
            org_id=oid, cloud_account_id=acct.id,
            resource_arn=f"arn:aws:ec2:us-east-1:111122223333:volume/vol-{uuid.uuid4().hex[:8]}",
            resource_id="vol-0123456789abcdef0", name="data-vol", resource_type="ebs_volume", region="us-east-1",
            environment="prod", specs={"volume_type": "gp2", "size_gib": 500}, monthly_cost_usd=200.0,
        )
        s.add(res)
        await s.flush()
        finding = WasteFinding(
            org_id=oid, resource_id=res.id, finding_key=f"{res.resource_id}:gp2_to_gp3:{uuid.uuid4().hex[:4]}",
            finding_type="gp2_to_gp3", workload_class="healthy", current_monthly_usd=200.0,
            projected_monthly_usd=200.0 - savings, monthly_savings_usd=savings,
            recommended_action={"action": "modify_volume_type", "summary": "gp2 -> gp3", "automatable": True},
            safety_score=safety, safety_breakdown=[], blast_radius_graph={"nodes": [], "edges": []},
            patch_preview={"success": False, "error": "seeded"}, status="open",
            iac_mapping={"mode": "terraform", "tier": 1, "resolver": "tfstate", "file_path": "envs/prod/storage.tf",
                         "line_start": 3, "patch_plan": [{"op": "update_attribute", "file": "envs/prod/storage.tf",
                                                          "block_labels": ["aws_ebs_volume", "data"],
                                                          "attr": "type", "value": '"gp3"'}]},
        )
        s.add(finding)
        await s.flush()
        out = {"finding_id": str(finding.id), "account_id": str(acct.id), "pr_id": ""}
        if with_pr:
            pr = RemediationPR(
                org_id=oid, finding_id=finding.id, repo_full_name="acme/infra", pr_number=7,
                pr_url="https://github.com/acme/infra/pull/7", branch_name="finops/remediate-x", title="t",
                hcl_diff="--- a\n+++ b\n", rollback_script="#!/usr/bin/env bash\necho rollback\n", pr_state="open",
            )
            s.add(pr)
            await s.flush()
            out["pr_id"] = str(pr.id)
        return out


async def test_tenant_isolation(client: httpx.AsyncClient) -> None:
    alice = await register(client, org="Alice Co")
    bob = await register(client, org="Bob Co")
    a = await seed_finding(alice["org"]["id"])
    await seed_finding(bob["org"]["id"], savings=999.0)

    mine = (await client.get("/findings", headers=alice["headers"])).json()
    assert mine["total"] == 1
    assert mine["items"][0]["id"] == a["finding_id"]
    assert mine["items"][0]["monthly_savings_usd"] == 120.0
    assert mine["items"][0]["annual_savings_usd"] == 1440.0
    assert mine["items"][0]["has_pr"] is True

    for path in (f"/findings/{a['finding_id']}", f"/findings/{a['finding_id']}/telemetry",
                 f"/prs/{a['pr_id']}", f"/prs/{a['pr_id']}/rollback.sh"):
        resp = await client.get(path, headers=bob["headers"])
        assert resp.status_code == 404, path
    resp = await client.post(f"/findings/{a['finding_id']}/dismiss", json={"reason": "x"}, headers=bob["headers"])
    assert resp.status_code == 404
    resp = await client.post(f"/findings/{a['finding_id']}/remediate", json={}, headers=bob["headers"])
    assert resp.status_code == 404
    assert (await client.delete(f"/cloud-accounts/{a['account_id']}", headers=bob["headers"])).status_code == 404
    assert (await client.patch(f"/cloud-accounts/{a['account_id']}", headers=bob["headers"],
                               json={"regions": ["eu-north-1"]})).status_code == 404

    bob_prs = (await client.get("/prs", headers=bob["headers"])).json()
    assert bob_prs["total"] == 1 and bob_prs["items"][0]["id"] != a["pr_id"]
    dash = (await client.get("/dashboard/summary", headers=bob["headers"])).json()
    assert dash["findings_count"] == 1 and dash["resources_count"] == 1
    assert dash["identified_waste_monthly_usd"] == 999.0
    ledger = (await client.get("/ledger/summary", headers=bob["headers"])).json()
    assert ledger["pending_pr_monthly_usd"] == 999.0


async def test_finding_detail_and_pr_endpoints(client: httpx.AsyncClient) -> None:
    alice = await register(client)
    ids = await seed_finding(alice["org"]["id"])
    h = alice["headers"]
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=h)).json()
    assert detail["resource"]["specs"]["volume_type"] == "gp2"
    assert detail["pr"]["id"] == ids["pr_id"]
    assert detail["rollback_preview"].startswith("#!/usr/bin/env bash")
    tele = (await client.get(f"/findings/{ids['finding_id']}/telemetry", headers=h)).json()
    assert tele["resource_id"] == "vol-0123456789abcdef0" and tele["series"] == []

    pr = (await client.get(f"/prs/{ids['pr_id']}", headers=h)).json()
    assert pr["pr_number"] == 7 and pr["ledger"] == []
    script = await client.get(f"/prs/{ids['pr_id']}/rollback.sh", headers=h)
    assert script.headers["content-type"].startswith("text/x-shellscript")
    assert 'filename="rollback_vol-0123456789abcdef0.sh"' in script.headers["content-disposition"]
    sim = await client.post(f"/prs/{ids['pr_id']}/simulate-merge", headers=h)
    assert sim.status_code == 403  # not a demo org

    assert (await client.get("/findings?min_savings=500", headers=h)).json()["total"] == 0
    assert (await client.get("/findings?q=DATA-vol&status=open,blocked_safety", headers=h)).json()["total"] == 1
    assert (await client.get("/prs?state=merged", headers=h)).json()["total"] == 0
    export = await client.get("/ledger/export?format=json", headers=h)
    assert export.json() == {"items": [], "total": 0}


async def _as(client: httpx.AsyncClient, role: str) -> tuple[dict[str, Any], dict[str, str]]:
    session = await register(client, role=role)
    return session, await seed_finding(session["org"]["id"])


async def test_rbac_viewer(client: httpx.AsyncClient) -> None:
    session, ids = await _as(client, "viewer")
    h = session["headers"]
    for path in ("/findings", "/policies", "/audit-logs", "/dashboard/summary", "/ledger/entries", "/cloud-accounts"):
        assert (await client.get(path, headers=h)).status_code == 200, path
    policy = {"min_monthly_savings_usd": 1, "min_safety_score_auto_pr": 0.9, "min_safety_score_manual_pr": 0.85}
    for method, path, body in (
        ("POST", f"/findings/{ids['finding_id']}/dismiss", {"reason": "noise"}),
        ("POST", f"/findings/{ids['finding_id']}/remediate", {}),
        ("POST", "/scans/trigger", {}),
        ("POST", f"/prs/{ids['pr_id']}/simulate-merge", None),
        ("GET", "/onboarding/aws-template", None),
        ("PUT", "/policies", policy),
        ("DELETE", f"/cloud-accounts/{ids['account_id']}", None),
        ("PATCH", f"/cloud-accounts/{ids['account_id']}", {"regions": ["eu-north-1"]}),
        ("POST", "/demo/reset", None),
    ):
        resp = await client.request(method, path, json=body, headers=h)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json()["detail"]["code"] == "forbidden"


async def test_rbac_engineer(client: httpx.AsyncClient) -> None:
    session, ids = await _as(client, "engineer")
    h = session["headers"]
    policy = {"min_monthly_savings_usd": 1, "min_safety_score_auto_pr": 0.9, "min_safety_score_manual_pr": 0.85}
    assert (await client.put("/policies", headers=h, json=policy)).status_code == 403
    assert (await client.delete(f"/cloud-accounts/{ids['account_id']}", headers=h)).status_code == 403
    assert (await client.patch(f"/cloud-accounts/{ids['account_id']}", headers=h,
                               json={"regions": ["eu-north-1"]})).status_code == 403
    assert (await client.get("/onboarding/aws-template", headers=h)).status_code == 200
    dismissed = await client.post(f"/findings/{ids['finding_id']}/dismiss", json={"reason": "known"}, headers=h)
    assert dismissed.status_code == 409  # an open PR exists for the seeded finding


async def test_safety_block_requires_admin_override(client: httpx.AsyncClient) -> None:
    eng = await register(client, role="engineer")
    ids = await seed_finding(eng["org"]["id"], safety=0.6, with_pr=False)
    resp = await client.post(f"/findings/{ids['finding_id']}/remediate",
                             json={"override_safety": True, "override_reason": "trust me"}, headers=eng["headers"])
    assert resp.status_code == 403

    adm = await register(client)
    ids = await seed_finding(adm["org"]["id"], safety=0.6, with_pr=False)
    blocked = await client.post(f"/findings/{ids['finding_id']}/remediate", json={}, headers=adm["headers"])
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "safety_blocked"
    no_reason = await client.post(f"/findings/{ids['finding_id']}/remediate", json={"override_safety": True},
                                  headers=adm["headers"])
    assert no_reason.status_code == 422
    assert no_reason.json()["detail"]["code"] == "override_reason_required"


async def test_dismiss_and_audit(client: httpx.AsyncClient) -> None:
    session = await register(client)
    oid = uuid.UUID(session["org"]["id"])
    ids = await seed_finding(session["org"]["id"])
    async with tenant_session(oid) as s:
        await s.execute(delete(RemediationPR).where(RemediationPR.org_id == oid))
    resp = await client.post(f"/findings/{ids['finding_id']}/dismiss", json={"reason": "  planned migration "},
                             headers=session["headers"])
    assert resp.status_code == 200
    assert resp.json()["status"] == "dismissed"
    detail = (await client.get(f"/findings/{ids['finding_id']}", headers=session["headers"])).json()
    assert detail["dismissed_reason"] == "planned migration"
    logs = (await client.get("/audit-logs?action=finding_dismissed", headers=session["headers"])).json()
    assert logs["total"] == 1
    assert logs["items"][0]["actor_email"] == session["email"]
    assert logs["items"][0]["metadata"]["reason"] == "planned migration"


__all__ = ["WasteFinding", "seed_finding"]
