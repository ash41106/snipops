"""Unit tests for the detector orchestration rules and the RDS / NAT / EIP / snapshot detectors."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from worker.detectors import DetectionContext, apply_rules, eip_snapshots, nat, rds
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    Environment,
    FindingType,
    MetricSeries,
    PolicyConfig,
    RecommendedAction,
    ResourceType,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.pricing.catalog import PricingCatalog
from worker.providers.base import ICloudProvider

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
CATALOG = PricingCatalog.load_default()


class _Cloud:
    """Minimal stand-in: only ``get_network_dependencies`` is used by these detectors."""

    def __init__(self, deps: dict[str, Any] | None = None) -> None:
        self.deps = deps or {}

    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]:
        return self.deps.get(resource_id, {"resource_id": resource_id, "region": region})


def _ctx(resources: list[DiscoveredResource], **kw: Any) -> DetectionContext:
    cloud: ICloudProvider = kw.pop("cloud", _Cloud())  # type: ignore[assignment]
    return DetectionContext(
        cloud=cloud,
        resources=resources,
        series=kw.pop("series", {}),
        analyses=kw.pop("analyses", {}),
        catalog=CATALOG,
        now=NOW,
        policy=kw.pop("policy", PolicyConfig()),
        cloudtrail=kw.pop("cloudtrail", {}),
    )


def _hourly(metric: str, ns: str, values: list[float], unit: str = "count") -> MetricSeries:
    start = NOW - timedelta(hours=len(values))
    return MetricSeries(
        metric=metric,
        namespace=ns,
        unit=unit,  # type: ignore[arg-type]
        timestamps=[start + timedelta(hours=i) for i in range(len(values))],
        values=values,
    )


def _res(
    rid: str, rtype: ResourceType, specs: dict[str, Any], cost: float = 0.0, **kw: Any
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=rid,
        resource_arn=f"arn:{rid}",
        resource_type=rtype,
        region="us-east-1",
        account_id="1",
        specs=specs,
        monthly_cost_usd=cost,
        **kw,
    )


def _finding(
    rid: str, rtype: ResourceType, ft: FindingType, action: ActionKind, savings: float, **evidence: Any
) -> CandidateFinding:
    return CandidateFinding(
        resource_id=rid,
        resource_type=rtype,
        finding_type=ft,
        workload_class=WorkloadClass.STATIC_WASTE,
        detector="t",
        current_monthly_usd=savings,
        projected_monthly_usd=0.0,
        monthly_savings_usd=savings,
        recommended_action=RecommendedAction(action=action, summary="s", rationale="r"),
        evidence=evidence,
    )


# ------------------------------------------------------------------------------- rules


def test_min_savings_filter_keeps_advisories_eips_and_batched_types() -> None:
    vol_a = _res("vol-a", ResourceType.EBS_VOLUME, {"volume_type": "gp2"})
    fs = [
        _finding("i-1", ResourceType.EC2_INSTANCE, FindingType.BURSTY_EC2_ADVISORY, ActionKind.ADVISORY, 0.0),
        _finding("eip-1", ResourceType.EIP, FindingType.UNASSOCIATED_EIP, ActionKind.TEARDOWN, 3.65),
        _finding(
            "vol-a", ResourceType.EBS_VOLUME, FindingType.GP2_TO_GP3, ActionKind.MODIFY_VOLUME_TYPE, 20.0
        ),
        _finding(
            "vol-b", ResourceType.EBS_VOLUME, FindingType.GP2_TO_GP3, ActionKind.MODIFY_VOLUME_TYPE, 10.0
        ),
        _finding(
            "snap-1",
            ResourceType.EBS_SNAPSHOT,
            FindingType.STALE_SNAPSHOT,
            ActionKind.BATCH_CLEANUP_RUNBOOK,
            5.0,
        ),
    ]
    out = {f.key for f in apply_rules(fs, _ctx([vol_a]))}
    assert out == {
        "i-1:bursty_ec2_advisory",
        "eip-1:unassociated_eip",
        "vol-a:gp2_to_gp3",
        "vol-b:gp2_to_gp3",
    }


def test_rules_drop_rds_teardown_and_bursty_resize_and_duplicates() -> None:
    an = WorkloadAnalysis(resource_id="i-b", workload_class=WorkloadClass.BURSTY_CRON, window_days=90)
    fs = [
        _finding("db", ResourceType.RDS_INSTANCE, FindingType.IDLE_RDS, ActionKind.TEARDOWN, 900.0),
        _finding("i-b", ResourceType.EC2_INSTANCE, FindingType.RIGHTSIZE_EC2, ActionKind.RESIZE, 300.0),
        _finding("i-c", ResourceType.EC2_INSTANCE, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, 300.0),
        _finding("i-c", ResourceType.EC2_INSTANCE, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, 300.0),
    ]
    out = apply_rules(fs, _ctx([], analyses={"i-b": an}))
    assert [f.key for f in out] == ["i-c:zombie_ec2"]


def test_supersede_gp2_on_removed_instance_and_eip_of_idle_nat() -> None:
    vol = _res("vol-r", ResourceType.EBS_VOLUME, {"volume_type": "gp2", "attached_instance_id": "i-z"})
    fs = [
        _finding("i-z", ResourceType.EC2_INSTANCE, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, 500.0),
        _finding(
            "vol-r", ResourceType.EBS_VOLUME, FindingType.GP2_TO_GP3, ActionKind.MODIFY_VOLUME_TYPE, 40.0
        ),
        _finding(
            "nat-1",
            ResourceType.NAT_GATEWAY,
            FindingType.IDLE_NAT,
            ActionKind.TEARDOWN,
            36.5,
            eip_allocation_id="eipalloc-1",
        ),
        _finding("eipalloc-1", ResourceType.EIP, FindingType.UNASSOCIATED_EIP, ActionKind.TEARDOWN, 3.65),
    ]
    sup = {f.key: f.superseded_by for f in apply_rules(fs, _ctx([vol]))}
    assert sup["vol-r:gp2_to_gp3"] == "i-z:zombie_ec2"
    assert sup["eipalloc-1:unassociated_eip"] == "nat-1:idle_nat"
    assert sup["i-z:zombie_ec2"] is None


# ------------------------------------------------------------------------------- RDS


def _rds(rid: str, **specs: Any) -> DiscoveredResource:
    base = {
        "instance_class": "db.r5.4xlarge",
        "engine": "postgres",
        "multi_az": True,
        "status": "available",
        "storage_type": "gp2",
        "allocated_storage_gib": 2000,
        "ram_gb": 128,
    }
    base.update(specs)
    inst = CATALOG.rds_instance_monthly("us-east-1", base["instance_class"], multi_az=base["multi_az"]) or 0.0
    stor = CATALOG.rds_storage_monthly(
        "us-east-1", base["storage_type"], base["allocated_storage_gib"], multi_az=base["multi_az"]
    )
    return _res(rid, ResourceType.RDS_INSTANCE, base, inst + stor, environment=Environment.STAGING)


async def test_rds_idle_runbook_never_teardown() -> None:
    db = _rds("db-idle")
    conns = [50.0] * (56 * 24) + [0.0] * (34 * 24)
    ctx = _ctx(
        [db], series={"db-idle": {"DatabaseConnections": _hourly("DatabaseConnections", "AWS/RDS", conns)}}
    )
    (f,) = await rds.detect(ctx)
    assert f.finding_type == FindingType.IDLE_RDS
    assert f.recommended_action.action == ActionKind.SNAPSHOT_AND_STOP_RUNBOOK
    assert f.evidence["zero_connection_days"] in (33, 34)
    inst = CATALOG.rds_instance_monthly("us-east-1", "db.r5.4xlarge", multi_az=True)
    assert f.monthly_savings_usd == pytest.approx(inst)


async def test_rds_short_idle_not_flagged() -> None:
    db = _rds("db-short")
    conns = [50.0] * (80 * 24) + [0.0] * (10 * 24)
    ctx = _ctx(
        [db], series={"db-short": {"DatabaseConnections": _hourly("DatabaseConnections", "AWS/RDS", conns)}}
    )
    assert await rds.detect(ctx) == []


async def test_rds_rightsize_replica() -> None:
    from worker.domain import SeriesStats

    db = _rds(
        "db-rep",
        instance_class="db.r5.8xlarge",
        ram_gb=256,
        storage_type="gp3",
        allocated_storage_gib=3000,
        is_replica=True,
        replica_source="db-primary",
    )

    def st(metric: str, p999: float) -> SeriesStats:
        return SeriesStats(
            metric=metric,
            window_days=90,
            n_points=2160,
            mean=p999 / 2,
            p50=p999 / 2,
            p95=p999,
            p99=p999,
            p999=p999,
            max=p999,
        )

    an = WorkloadAnalysis(
        resource_id="db-rep",
        workload_class=WorkloadClass.OVERPROVISIONED,
        window_days=90,
        has_memory_metric=True,
        stats={
            "CPUUtilization": st("CPUUtilization", 11.0),
            "mem_used_percent": st("mem_used_percent", 29.5),
        },
        reasons=["P99.9 CPU 11.0 %"],
    )
    conns = [120.0] * (90 * 24)
    ctx = _ctx(
        [db],
        analyses={"db-rep": an},
        series={"db-rep": {"DatabaseConnections": _hourly("DatabaseConnections", "AWS/RDS", conns)}},
    )
    (f,) = await rds.detect(ctx)
    assert f.finding_type == FindingType.RIGHTSIZE_RDS
    assert f.recommended_action.target == {"instance_class": "db.r5.4xlarge"}
    big = CATALOG.rds_instance_monthly("us-east-1", "db.r5.8xlarge", multi_az=True) or 0.0
    small = CATALOG.rds_instance_monthly("us-east-1", "db.r5.4xlarge", multi_az=True) or 0.0
    assert f.monthly_savings_usd == pytest.approx(big - small)


# ------------------------------------------------------------------------------- NAT


def _nat_series(values: list[float]) -> dict[str, MetricSeries]:
    return {m: _hourly(m, "AWS/NATGateway", values) for m in nat.NAT_METRICS}


async def test_nat_idle_removes_eip_and_routes() -> None:
    gw = _res(
        "nat-1",
        ResourceType.NAT_GATEWAY,
        {
            "state": "available",
            "allocation_id": "eipalloc-9",
            "connectivity_type": "public",
            "vpc_id": "vpc-1",
        },
        CATALOG.nat_monthly("us-east-1"),
    )
    eip = _res(
        "eipalloc-9",
        ResourceType.EIP,
        {"association_id": "eipassoc-1"},
        CATALOG.public_ipv4_monthly("us-east-1"),
    )
    deps = {
        "nat-1": {
            "route_tables": [
                {
                    "route_table_id": "rtb-1",
                    "vpc_id": "vpc-1",
                    "associated_subnets": ["s-1"],
                    "routes": [{"destination": "0.0.0.0/0", "target": "nat-1"}],
                }
            ]
        }
    }
    values = [1e6] * (20 * 24) + [0.0] * (70 * 24)
    ctx = _ctx([gw, eip], series={"nat-1": _nat_series(values)}, cloud=_Cloud(deps))
    (f,) = await nat.detect(ctx)
    assert f.finding_type == FindingType.IDLE_NAT
    assert f.evidence["zero_traffic_days"] >= 69
    assert f.recommended_action.target["removed_resources"] == ["nat-1", "eipalloc-9"]
    assert f.evidence["routes"][0]["route_table_id"] == "rtb-1"
    assert f.monthly_savings_usd == pytest.approx(
        CATALOG.nat_monthly("us-east-1") + CATALOG.public_ipv4_monthly("us-east-1")
    )


async def test_busy_nat_no_finding() -> None:
    gw = _res("nat-2", ResourceType.NAT_GATEWAY, {"state": "available"}, 32.85)
    ctx = _ctx([gw], series={"nat-2": _nat_series([5e8] * (90 * 24))})
    assert await nat.detect(ctx) == []


# ------------------------------------------------------------------------------- EIP / snapshots


async def test_eip_threshold_uses_cloudtrail() -> None:
    def ev(days: float, name: str) -> dict[str, Any]:
        return {"EventName": name, "EventTime": NOW - timedelta(days=days)}

    old = _res("eipalloc-old", ResourceType.EIP, {"public_ip": "1.2.3.4"}, 3.65)
    new = _res("eipalloc-new", ResourceType.EIP, {"public_ip": "1.2.3.5"}, 3.65)
    used = _res("eipalloc-used", ResourceType.EIP, {"association_id": "eipassoc-x"}, 3.65)
    ctx = _ctx(
        [old, new, used],
        cloudtrail={
            "eipalloc-old": [ev(100, "AllocateAddress"), ev(30, "DisassociateAddress")],
            "eipalloc-new": [ev(3, "DisassociateAddress")],
        },
    )
    out = await eip_snapshots.detect(ctx)
    assert [f.resource_id for f in out] == ["eipalloc-old"]
    assert out[0].evidence["days_unassociated"] == pytest.approx(30)


async def test_stale_snapshot_rules() -> None:
    def snap(rid: str, age: int, parent: bool = False, amis: list[str] | None = None) -> DiscoveredResource:
        return _res(
            rid,
            ResourceType.EBS_SNAPSHOT,
            {
                "volume_id": "vol-gone",
                "volume_size_gib": 100,
                "state": "completed",
                "start_time": (NOW - timedelta(days=age)).isoformat(),
                "parent_volume_exists": parent,
                "referenced_by_amis": amis or [],
                "storage_tier": "standard",
            },
            5.0,
        )

    ctx = _ctx(
        [
            snap("snap-old", 400),
            snap("snap-young", 100),
            snap("snap-parent", 400, parent=True),
            snap("snap-ami", 500, amis=["ami-1"]),
        ]
    )
    out = await eip_snapshots.detect(ctx)
    assert [f.resource_id for f in out] == ["snap-old"]
    assert out[0].recommended_action.action == ActionKind.BATCH_CLEANUP_RUNBOOK
