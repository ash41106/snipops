"""End-to-end demo flow: demo-session -> scan -> findings -> remediate -> PR -> simulate-merge -> ledger."""

from __future__ import annotations

import asyncio
import importlib
from typing import Any

import httpx
import pytest
from app.services.jobs import runner

ENGINE_MODULES = (
    "worker.detectors",
    "worker.iac",
    "worker.safety",
    "worker.discovery",
    "worker.telemetry",
    "worker.ml.changepoint",
    "worker.providers.demo_sandbox",
    "worker.providers.demo_vcs",
)


def _missing_engines() -> str | None:
    for module in ENGINE_MODULES:
        try:
            importlib.import_module(module)
        except Exception as exc:
            return f"engine module {module} is not importable yet ({type(exc).__name__}: {exc})"
    from worker.remediation.binaries import resolve_binary

    if resolve_binary("hcl-patcher") is None:
        return "hcl-patcher binary is not built (packages/hcl-patcher/bin)"
    return None


_SKIP_REASON = _missing_engines()
pytestmark = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")


async def _wait_job(client: httpx.AsyncClient, headers: dict[str, str], job_id: str, timeout: float = 900) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        job = (await client.get(f"/jobs/{job_id}", headers=headers)).json()
        if job["status"] in {"completed", "failed"}:
            return job
        if loop.time() > deadline:
            raise AssertionError(f"job {job_id} did not finish: {job}")
        await asyncio.sleep(0.5)


@pytest.mark.slow
async def test_demo_flow_end_to_end(client: httpx.AsyncClient) -> None:
    resp = await client.post("/auth/demo-session", json={})
    assert resp.status_code == 200, resp.text
    session = resp.json()
    client.cookies.clear()
    h = {"Authorization": f"Bearer {session['access_token']}"}
    assert session["org"]["is_demo_mode"] is True

    scan = await _wait_job(client, h, session["initial_scan_job_id"])
    assert scan["status"] == "completed", scan
    status = (await client.get(f"/scans/{scan['id']}/status", headers=h)).json()
    assert [s["key"] for s in status["steps"]] == [
        "scanning_aws", "running_ml", "mapping_iac", "calculating_blast_radius", "completed",
    ]

    findings = (await client.get("/findings?limit=500", headers=h)).json()
    assert findings["total"] > 0
    dash = (await client.get("/dashboard/summary", headers=h)).json()
    assert dash["resources_count"] > 0 and dash["identified_waste_monthly_usd"] > 0
    assert dash["quick_wins"] and all(q["manual_pr_allowed"] for q in dash["quick_wins"])

    candidates = [
        f for f in findings["items"]
        if f["status"] == "open" and f["manual_pr_allowed"] and f["safety_score"] >= 0.85
        and f["iac"]["mode"] == "terraform" and f["recommended_action"].get("automatable", True)
    ]
    candidates.sort(key=lambda f: f["finding_type"] != "gp2_to_gp3")
    target: dict[str, Any] | None = None
    for cand in candidates:
        detail = (await client.get(f"/findings/{cand['id']}", headers=h)).json()
        if detail["iac_mapping"].get("patch_plan"):
            target = cand
            break
    assert target is not None, (
        f"the demo scan produced no remediable finding with a Terraform patch plan "
        f"({len(candidates)} terraform-mapped candidates)"
    )
    tele = (await client.get(f"/findings/{target['id']}/telemetry?resolution=1h", headers=h)).json()
    assert tele["resource_id"] == target["resource"]["resource_id"]

    rem = await client.post(f"/findings/{target['id']}/remediate", json={}, headers=h)
    assert rem.status_code == 200, rem.text
    job = await _wait_job(client, h, rem.json()["job_id"])
    assert job["status"] == "completed", (
        f"{target['finding_type']} on {target['resource']['resource_id']}: {job['error']}\n"
        + "\n".join(
            f"[{st['status']}] {st['name']} ({st['runner']}): {st.get('output', '')[:400]}"
            for st in ((job["result"] or {}).get("validation") or {}).get("steps", [])
        )
    )
    pr_id = job["result"]["pr_id"]

    pr = (await client.get(f"/prs/{pr_id}", headers=h)).json()
    assert pr["pr_state"] == "simulated_open"
    assert pr["hcl_diff"] and pr["rollback_script"]
    assert (await client.get(f"/findings/{target['id']}", headers=h)).json()["status"] == "pr_created"
    again = await client.post(f"/findings/{target['id']}/remediate", json={}, headers=h)
    assert again.status_code == 409

    merged = await client.post(f"/prs/{pr_id}/simulate-merge", headers=h)
    assert merged.status_code == 200, merged.text
    body = merged.json()
    assert body["pr"]["pr_state"] == "simulated_merged"
    assert sorted(e["verification_window"] for e in body["ledger"]) == ["T+30d", "T+7d"]

    summary = (await client.get("/ledger/summary", headers=h)).json()
    assert summary["realized_verified_monthly_usd"] > 0
    entries = (await client.get("/ledger/entries", headers=h)).json()
    assert entries["total"] == 2
    csv_export = await client.get("/ledger/export?format=csv", headers=h)
    assert csv_export.headers["content-type"].startswith("text/csv")
    assert len(csv_export.text.strip().splitlines()) == 3

    reset = await client.post("/demo/reset", headers=h)
    assert reset.status_code == 200
    reset_job = await _wait_job(client, h, reset.json()["job_id"])
    assert reset_job["status"] == "completed", reset_job
    assert (await client.get("/prs", headers=h)).json()["total"] == 0
    await runner.drain(timeout=60)


@pytest.mark.slow
async def test_demo_scan_log_retention_and_full_scream_test(client: httpx.AsyncClient) -> None:
    resp = await client.post("/auth/demo-session", json={})
    assert resp.status_code == 200, resp.text
    session = resp.json()
    client.cookies.clear()
    h = {"Authorization": f"Bearer {session['access_token']}"}
    assert (await _wait_job(client, h, session["initial_scan_job_id"]))["status"] == "completed"

    # The published demo numbers (README, marketing pages, CONTRACTS.md): change them together.
    dash = (await client.get("/dashboard/summary", headers=h)).json()
    assert dash["resources_count"] == 47 and dash["findings_count"] == 37
    assert f"{dash['identified_waste_monthly_usd'] / 1000:.1f}" == "17.9"
    assert round(dash["monthly_cloud_spend_usd"] / 1000) == 57
    every = (await client.get("/findings?limit=500&status=open,blocked_safety,ignored_by_policy,pr_created,merged,dismissed",
                              headers=h)).json()
    assert every["total"] == 37

    items = (await client.get("/findings?limit=500&status=open,blocked_safety", headers=h)).json()["items"]
    # The hidden-tax log group: 2,400 GB kept for 400 days at $0.03/GB-month, 92.5 % older than 30 days.
    logs = [f for f in items if f["finding_type"] == "log_no_retention"
            and f["resource"]["resource_id"] == "/acme/prod/api-access"]
    assert len(logs) == 1
    assert abs(logs[0]["monthly_savings_usd"] - 2400 * 0.03 * (1 - 30 / 400)) < 0.5

    zombies = {f["resource"]["name"]: f for f in items if f["finding_type"] == "zombie_ec2"}
    # The DR standby is blocked by the safety gate and the ETL workers use count: the card says why.
    dr = (await client.get(f"/findings/{zombies['prod-dr-standby-mumbai']['id']}/scream-test", headers=h)).json()
    assert dr["stage"] == "unavailable" and dr["reason"] == "the finding is blocked_safety" and dr["demo"] is True
    etl = (await client.get(f"/findings/{zombies['staging-etl-worker-1']['id']}/scream-test", headers=h)).json()
    assert etl["stage"] == "unavailable" and "loop" in etl["reason"]

    # The report builder is the showcase: stop PR, simulated merge, rescan, ready, delete PR.
    url = f"/findings/{zombies['staging-report-builder']['id']}/scream-test"
    assert (await client.get(url, headers=h)).json()["stage"] == "available"
    start = await client.post(url, json={"wait_days": 7}, headers=h)
    assert start.status_code == 200, start.text
    job = await _wait_job(client, h, start.json()["job_id"])
    assert job["status"] == "completed", job.get("error")
    st = (await client.get(url, headers=h)).json()
    assert st["stage"] == "stopping"
    stop_pr = (await client.get(f"/prs/{st['stop_pr_id']}", headers=h)).json()
    assert "aws_ec2_instance_state" in stop_pr["hcl_diff"] and stop_pr["branch_name"].startswith("finops/scream-stop-")

    assert (await client.post(f"/prs/{st['stop_pr_id']}/simulate-merge", headers=h)).status_code == 200
    rescan = await client.post("/scans/trigger", json={}, headers=h)
    assert rescan.status_code == 202, rescan.text
    assert (await _wait_job(client, h, rescan.json()["job_id"]))["status"] == "completed"
    st = (await client.get(url, headers=h)).json()
    assert st["stage"] == "ready", st

    fin = await client.post(url + "/finish", headers=h)
    assert fin.status_code == 200, fin.text
    job = await _wait_job(client, h, fin.json()["job_id"])
    assert job["status"] == "completed", job.get("error")
    st = (await client.get(url, headers=h)).json()
    assert st["stage"] == "deleting" and st["finish_pr_id"]
    delete_pr = (await client.get(f"/prs/{st['finish_pr_id']}", headers=h)).json()
    assert 'resource "aws_instance" "report_builder"' in delete_pr["hcl_diff"]
    await runner.drain(timeout=60)


@pytest.mark.slow
async def test_demo_scream_test_screamed_path(client: httpx.AsyncClient) -> None:
    session = (await client.post("/auth/demo-session", json={})).json()
    client.cookies.clear()
    h = {"Authorization": f"Bearer {session['access_token']}"}
    assert (await _wait_job(client, h, session["initial_scan_job_id"]))["status"] == "completed"
    items = (await client.get("/findings?limit=500", headers=h)).json()["items"]
    target = next(f for f in items if f["resource"]["name"] == "staging-report-builder")
    url = f"/findings/{target['id']}/scream-test"
    job = await _wait_job(client, h, (await client.post(url, json={"wait_days": 7}, headers=h)).json()["job_id"])
    assert job["status"] == "completed", job.get("error")
    stop_id = (await client.get(url, headers=h)).json()["stop_pr_id"]
    assert (await client.post(f"/prs/{stop_id}/simulate-merge", headers=h)).status_code == 200

    out = await client.post(url + "/demo-scream", headers=h)
    assert out.status_code == 200 and out.json()["stage"] == "screamed", out.text
    # A rescan keeps it running (the stop no longer applies), so the delete is never offered.
    rescan = await client.post("/scans/trigger", json={}, headers=h)
    assert (await _wait_job(client, h, rescan.json()["job_id"]))["status"] == "completed"
    assert (await client.get(url, headers=h)).json()["stage"] == "screamed"
    assert (await client.post(url + "/finish", headers=h)).status_code == 409
    await runner.drain(timeout=60)
