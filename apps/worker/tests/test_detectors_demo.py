"""End-to-end detector run over the deterministic demo world (CONTRACTS §3 roster)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from worker.detectors import DetectionContext, run_all_detectors
from worker.discovery import discover_inventory
from worker.domain import (
    ActionKind,
    CandidateFinding,
    FindingType,
    PolicyConfig,
    ResourceType,
)
from worker.ml.changepoint import analyze_workload
from worker.pricing.catalog import PricingCatalog
from worker.providers.demo_sandbox import DemoSandboxProvider
from worker.telemetry import fetch_resource_metrics

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


async def _scan() -> list[CandidateFinding]:
    provider = DemoSandboxProvider(now=NOW)
    catalog = PricingCatalog.load_default()
    resources = await discover_inventory(
        provider, account_id=provider.ACCOUNT_ID, regions=list(provider.REGIONS), catalog=catalog, now=NOW
    )
    # The 43-resource roster plus the CloudWatch Logs groups (outside the roster).
    assert sum(r.resource_type is not ResourceType.LOG_GROUP for r in resources) == 43
    assert sum(r.resource_type is ResourceType.LOG_GROUP for r in resources) == len(provider.LOG_GROUPS)
    start = NOW - timedelta(days=90)
    fetched = await asyncio.gather(
        *(fetch_resource_metrics(provider, r, start=start, end=NOW) for r in resources)
    )
    series = {r.resource_id: s for r, s in zip(resources, fetched, strict=True)}
    analyses = {
        r.resource_id: analyze_workload(r, series[r.resource_id], now=NOW)
        for r in resources
        if r.resource_type in (ResourceType.EC2_INSTANCE, ResourceType.RDS_INSTANCE) and series[r.resource_id]
    }
    trails = await asyncio.gather(*(provider.lookup_cloudtrail_events(r.resource_id, 90) for r in resources))
    ctx = DetectionContext(
        cloud=provider,
        resources=resources,
        series=series,
        analyses=analyses,
        catalog=catalog,
        now=NOW,
        policy=PolicyConfig(),
        cloudtrail={r.resource_id: t for r, t in zip(resources, trails, strict=True)},
    )
    return await run_all_detectors(ctx)


@pytest.fixture(scope="module")
def findings() -> list[CandidateFinding]:
    return asyncio.run(_scan())


def _index(findings: list[CandidateFinding]) -> dict[str, dict[FindingType, CandidateFinding]]:
    out: dict[str, dict[FindingType, CandidateFinding]] = {}
    for f in findings:
        out.setdefault(f.resource_id, {})[f.finding_type] = f
    return out


def _active(findings: list[CandidateFinding]) -> dict[str, dict[FindingType, CandidateFinding]]:
    return _index([f for f in findings if not f.superseded_by])


def test_keys_unique(findings: list[CandidateFinding]) -> None:
    keys = [f.key for f in findings]
    assert len(keys) == len(set(keys))


def test_ec2_outcomes(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    expected = {
        "i-0f8a92b1c3d4e5f60": "m6i.large",
        "i-0b17d4e8a9c2f3016": "m6i.xlarge",
        "i-0c5e8f1a2b3d4c705": "m6i.large",
    }
    for rid, target in expected.items():
        f = by[rid][FindingType.RIGHTSIZE_EC2]
        assert f.recommended_action.target == {"instance_type": target}
    payroll = by["i-0d2a6b9c8e7f10a42"]
    assert set(payroll) == {FindingType.BURSTY_EC2_ADVISORY}
    assert payroll[FindingType.BURSTY_EC2_ADVISORY].monthly_savings_usd == 0.0
    # DR standby looks dead at detection time; the safety gate blocks it later (intent HIGH).
    assert FindingType.ZOMBIE_EC2 in by["i-0e9d4c3b2a1f0e5d7"]
    assert "i-0f1e2d3c4b5a69788" not in by  # healthy ingest


def test_dead_etl_workers_are_zombies(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    for rid in ("i-0a3f9c27e41b6d801", "i-0a3f9c27e41b6d802"):
        assert FindingType.ZOMBIE_EC2 in by.get(rid, {})


def test_rds_outcomes(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    idle = by["acme-staging-loadtest-pg"]
    assert set(idle) == {FindingType.IDLE_RDS}
    act = idle[FindingType.IDLE_RDS].recommended_action
    assert act.action == ActionKind.SNAPSHOT_AND_STOP_RUNBOOK and not act.automatable
    assert any("create-db-snapshot" in c for c in act.pre_actions)
    assert idle[FindingType.IDLE_RDS].evidence["zero_connection_days"] >= 33
    for rid in ("acme-prod-orders-replica-1", "acme-prod-orders-replica-2"):
        f = by[rid][FindingType.RIGHTSIZE_RDS]
        assert f.recommended_action.target == {"instance_class": "db.r5.4xlarge"}
        assert f.evidence["p999_freeable_memory_pct"] > 65
    assert "acme-prod-orders-primary" not in by
    assert all(
        f.recommended_action.action != ActionKind.TEARDOWN
        for f in findings
        if f.resource_type == ResourceType.RDS_INSTANCE
    )


def test_nat_outcomes(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    pairs = {
        "nat-0c4e9a7b2d1f30a01": "eipalloc-0a1b2c3d4e5f60106",
        "nat-0c4e9a7b2d1f30a02": "eipalloc-0a1b2c3d4e5f60107",
    }
    catalog = PricingCatalog.load_default()
    for nat_id, eip in pairs.items():
        f = by[nat_id][FindingType.IDLE_NAT]
        assert f.evidence["eip_allocation_id"] == eip
        assert f.evidence["zero_traffic_days"] >= 60
        assert eip in f.recommended_action.target["removed_resources"]
        assert f.evidence["routes"] and f.evidence["routes"][0]["destination"] == "0.0.0.0/0"
        region = "us-east-1" if nat_id.endswith("1") else "ap-south-1"
        expected = catalog.nat_monthly(region) + catalog.public_ipv4_monthly(region)
        assert f.monthly_savings_usd == pytest.approx(expected)
        assert eip not in by  # removed with the NAT, not a separate finding
    assert "nat-0c4e9a7b2d1f30a03" not in by
    assert "eipalloc-0a1b2c3d4e5f60105" not in by


def test_eip_and_snapshot_outcomes(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    for eip in (
        "eipalloc-0a1b2c3d4e5f60101",
        "eipalloc-0a1b2c3d4e5f60102",
        "eipalloc-0a1b2c3d4e5f60103",
        "eipalloc-0a1b2c3d4e5f60104",
    ):
        f = by[eip][FindingType.UNASSOCIATED_EIP]
        assert f.monthly_savings_usd > 0
    assert by["eipalloc-0a1b2c3d4e5f60101"][FindingType.UNASSOCIATED_EIP].evidence[
        "days_unassociated"
    ] == pytest.approx(63, abs=1)
    assert by["eipalloc-0a1b2c3d4e5f60103"][FindingType.UNASSOCIATED_EIP].evidence[
        "days_unassociated_is_lower_bound"
    ]
    for snap in ("snap-0d4e5f6a7b8c90201", "snap-0d4e5f6a7b8c90202", "snap-0d4e5f6a7b8c90203"):
        f = by[snap][FindingType.STALE_SNAPSHOT]
        assert f.recommended_action.action == ActionKind.BATCH_CLEANUP_RUNBOOK
        assert not f.recommended_action.automatable
    assert "snap-0d4e5f6a7b8c90204" not in by  # backs an AMI


def test_ebs_outcomes(findings: list[CandidateFinding]) -> None:
    by = _active(findings)
    for vol in (
        "vol-0a7c3e9f1b5d20001",
        "vol-0a7c3e9f1b5d20002",
        "vol-0a7c3e9f1b5d20003",
        "vol-0b8d4f0a2c6e30004",
        "vol-0b8d4f0a2c6e30005",
    ):
        assert FindingType.UNATTACHED_EBS in by[vol]
    assert "vol-0b8d4f0a2c6e30006" not in by  # recent PVC
    gp2 = [f"vol-0c1d2e3f4a5b600{n:02d}" for n in range(7, 17) if n != 12]
    for vol in gp2:
        assert FindingType.GP2_TO_GP3 in by[vol], vol
    assert by["vol-0c1d2e3f4a5b60013"][FindingType.GP2_TO_GP3].recommended_action.target == {
        "volume_type": "gp3",
        "iops": 12000,
        "throughput": 250,
    }


def test_supersede_rules(findings: list[CandidateFinding]) -> None:
    sup: dict[str, Any] = {f.key: f.superseded_by for f in findings if f.superseded_by}
    # DR root volume rides on the DR instance's teardown candidate (CONTRACTS §2.4 rule).
    assert sup["vol-0c1d2e3f4a5b60012:gp2_to_gp3"] == "i-0e9d4c3b2a1f0e5d7:zombie_ec2"
    # gp2 PVC volume being deleted does not also get a gp2 -> gp3 change.
    assert sup["vol-0b8d4f0a2c6e30004:gp2_to_gp3"] == "vol-0b8d4f0a2c6e30004:unattached_ebs"


def test_demo_log_groups(findings: list[CandidateFinding]) -> None:
    logs = {f.resource_id: f for f in findings if f.finding_type is FindingType.LOG_NO_RETENTION}
    # api-access (Terraform) and the console-made Lambda group; workers has a retention, audit is kept on purpose.
    assert set(logs) == {"/acme/prod/api-access", "/aws/lambda/legacy-thumbnailer"}
    assert all(f.monthly_savings_usd > 0 for f in logs.values())
