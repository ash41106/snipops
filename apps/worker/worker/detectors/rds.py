"""RDS detectors: idle databases and over-provisioned instance classes (SPEC §4 row 4).

HARD SAFETY RULE: a database never receives a destroy/teardown recommendation. Idle databases get a
manual "final snapshot + stop" runbook; over-provisioned ones get an in-place ``instance_class`` resize.
"""

from __future__ import annotations

import logging

from worker.detectors import DetectionContext
from worker.detectors._common import of_type, r2, trailing_run_days, trailing_values
from worker.domain import (
    HOURS_PER_MONTH,
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    RecommendedAction,
    ResourceType,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.ml.changepoint import CONNECTIONS, CPU, MEM
from worker.ml.pricing_optimizer import recommend_instance
from worker.ml.stl_analyzer import daily_buckets
from worker.pricing.catalog import PricingNotFoundError, normalize_rds_engine

log = logging.getLogger(__name__)

IDLE_MIN_ZERO_CONNECTION_DAYS = 21
LOOKBACK_DAYS = 90.0
RIGHTSIZE_CPU_P999_MAX = 15.0
RIGHTSIZE_MIN_FREEABLE_PCT = 65.0
RIGHTSIZE_MIN_WINDOW_DAYS = 30.0
_SKIP_STATUSES = {"stopped", "stopping", "deleting", "creating", "failed"}


def _engine(res: DiscoveredResource) -> str:
    return normalize_rds_engine(str(res.specs.get("engine") or "postgres"))


def idle_runbook_commands(res: DiscoveredResource, snapshot_id: str) -> list[str]:
    dbid, region = res.resource_id, res.region
    return [
        f"aws rds create-db-snapshot --db-instance-identifier {dbid} "
        f"--db-snapshot-identifier {snapshot_id} --region {region} "
        "--tags Key=snipops:reason,Value=idle-final-snapshot",
        f"aws rds wait db-snapshot-available --db-snapshot-identifier {snapshot_id} --region {region}",
        f"aws rds stop-db-instance --db-instance-identifier {dbid} --region {region}",
    ]


def _idle(ctx: DetectionContext, res: DiscoveredResource) -> CandidateFinding | None:
    conn = ctx.series.get(res.resource_id, {}).get(CONNECTIONS)
    ts, vals = trailing_values(conn, LOOKBACK_DAYS, ctx.now)
    if vals.size == 0:
        return None
    days, daily_max = daily_buckets(ts, vals.tolist(), how="max")
    zero_days = trailing_run_days(days, [bool(v <= 0.0) for v in daily_max])
    if zero_days < IDLE_MIN_ZERO_CONNECTION_DAYS:
        return None
    multi_az = bool(res.specs.get("multi_az"))
    iclass = str(res.specs.get("instance_class"))
    instance_monthly = ctx.catalog.rds_instance_monthly(res.region, iclass, _engine(res), multi_az=multi_az)
    if instance_monthly is None:
        instance_monthly = float(res.specs.get("instance_monthly_usd") or 0.0)
    current = res.monthly_cost_usd
    # A stopped instance stops instance-hour billing; storage (and the final snapshot) keep billing.
    projected = max(0.0, current - instance_monthly)
    snapshot_id = f"{res.resource_id}-snipops-final-{ctx.now:%Y%m%d}"
    an = ctx.analyses.get(res.resource_id)
    cpu = an.stats.get(CPU) if an else None
    _, cpu_vals = trailing_values(ctx.series.get(res.resource_id, {}).get(CPU), float(zero_days), ctx.now)
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.RDS_INSTANCE,
        finding_type=FindingType.IDLE_RDS,
        workload_class=WorkloadClass.DEAD,
        detector="rds.idle",
        current_monthly_usd=current,
        projected_monthly_usd=projected,
        monthly_savings_usd=max(0.0, current - projected),
        recommended_action=RecommendedAction(
            action=ActionKind.SNAPSHOT_AND_STOP_RUNBOOK,
            summary=f"Final snapshot, then stop idle database {res.resource_id} ({iclass})",
            rationale=(
                f"DatabaseConnections == 0 for {zero_days} consecutive days. Databases are never destroyed "
                "by SnipOps: take a final manual snapshot and stop the instance; delete only after the owner "
                "confirms the snapshot is sufficient."
            ),
            current={"instance_class": iclass, "status": res.specs.get("status"), "multi_az": multi_az},
            target={"status": "stopped", "final_snapshot_id": snapshot_id},
            destructive=False,
            automatable=False,
            pre_actions=idle_runbook_commands(res, snapshot_id),
            advisories=[
                "AWS restarts a stopped RDS instance automatically after 7 days; re-stop it on a schedule "
                "or delete it (keeping the final snapshot) once the owner signs off.",
                "Allocated storage keeps billing while the instance is stopped.",
            ],
        ),
        evidence={
            "zero_connection_days": zero_days,
            "zero_connection_threshold_days": IDLE_MIN_ZERO_CONNECTION_DAYS,
            "p999_cpu_pct_idle_window": r2(float(cpu_vals.max())) if cpu_vals.size else None,
            "p999_cpu_pct": r2(cpu.p999) if cpu else None,
            "instance_class": iclass,
            "engine": res.specs.get("engine"),
            "multi_az": multi_az,
            "allocated_storage_gib": res.specs.get("allocated_storage_gib"),
            "storage_type": res.specs.get("storage_type"),
            "instance_monthly_usd": r2(instance_monthly),
            "storage_monthly_usd": r2(projected),
            "final_snapshot_id": snapshot_id,
        },
        observation_window_days=an.window_days if an else LOOKBACK_DAYS,
        memory_metric_available=an.has_memory_metric if an else None,
        analysis=an,
    )


def _rightsize(
    ctx: DetectionContext, res: DiscoveredResource, an: WorkloadAnalysis
) -> CandidateFinding | None:
    if an.workload_class != WorkloadClass.OVERPROVISIONED or an.window_days < RIGHTSIZE_MIN_WINDOW_DAYS:
        return None
    cpu, mem = an.stats.get(CPU), an.stats.get(MEM)
    if cpu is None or mem is None:  # FreeableMemory is always published by RDS; no memory -> no data
        return None
    freeable_pct = 100.0 - mem.p999
    if cpu.p999 >= RIGHTSIZE_CPU_P999_MAX or freeable_pct <= RIGHTSIZE_MIN_FREEABLE_PCT:
        return None
    iclass = str(res.specs.get("instance_class"))
    engine = _engine(res)
    rec = recommend_instance(
        catalog=ctx.catalog,
        kind="rds",
        region=res.region,
        current_type=iclass,
        cpu_p999_pct=cpu.p999,
        mem_p999_pct=mem.p999,
        environment=res.environment,
        engine=engine,
    )
    if rec is None:
        return None
    multi_az = bool(res.specs.get("multi_az"))
    factor = 2.0 if multi_az else 1.0
    savings = (rec.current_hourly_usd - rec.target_hourly_usd) * HOURS_PER_MONTH * factor
    current = res.monthly_cost_usd or rec.current_monthly_usd * factor
    projected = max(0.0, current - savings)
    replica = bool(res.specs.get("is_replica"))
    advisories = list(rec.notes)
    advisories += [f"Alternative: {a.target_type} — {a.reason}" for a in rec.alternatives]
    advisories.append(
        "Apply during the maintenance window (apply_immediately = false); Multi-AZ fails over to the "
        "resized standby, causing a brief connection reset."
    )
    if replica:
        advisories.append(
            f"Read replica of {res.specs.get('replica_source')}: "
            "confirm replica lag stays within SLO after the resize."
        )
    from worker.detectors.ec2 import _replay

    replay = _replay(ctx, res, "rds", rec.current_type, rec.target_type)
    if replay is not None and replay.get("verdict") == "inconclusive":
        advisories.append(
            f"Load replay INCONCLUSIVE on {rec.target_type}: it has less memory and there is no memory metric. "
            "Check memory before merging."
        )
    elif replay is not None and not replay["passed"]:
        advisories.append(
            f"Load replay FAILED on {rec.target_type}: recent telemetry would have saturated it. Review before merging."
        )
    try:
        storage = ctx.catalog.rds_storage_monthly(
            res.region,
            str(res.specs.get("storage_type") or "gp2"),
            float(res.specs.get("allocated_storage_gib") or 0),
            multi_az=multi_az,
        )
    except PricingNotFoundError:
        storage = None
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.RDS_INSTANCE,
        finding_type=FindingType.RIGHTSIZE_RDS,
        workload_class=WorkloadClass.OVERPROVISIONED,
        detector="rds.rightsize",
        current_monthly_usd=current,
        projected_monthly_usd=projected,
        monthly_savings_usd=savings,
        recommended_action=RecommendedAction(
            action=ActionKind.RESIZE,
            summary=f"Resize {rec.current_type} → {rec.target_type}",
            rationale="; ".join(an.reasons)
            + f". {rec.target_type} still satisfies the 70 % CPU / 75 % memory headroom targets and saves "
            f"{rec.savings_pct:.0f} % of instance cost.",
            current={"instance_class": rec.current_type},
            target={"instance_class": rec.target_type},
            destructive=False,
            automatable=True,
            advisories=advisories,
        ),
        evidence={
            "p999_cpu_pct": r2(cpu.p999),
            "p999_mem_used_pct": r2(mem.p999),
            "p999_freeable_memory_pct": r2(freeable_pct),
            "window_days": r2(an.window_days),
            "required_vcpu": rec.constraints["required_vcpu"],
            "required_ram_gb": rec.constraints["required_ram_gb"],
            "size_steps_down": rec.size_steps_down,
            "savings_pct": r2(rec.savings_pct),
            "multi_az": multi_az,
            "is_replica": replica,
            "replica_source": res.specs.get("replica_source"),
            "engine": engine,
            "storage_monthly_usd": r2(storage) if storage is not None else None,
            **({"replay": replay} if replay is not None else {}),
        },
        observation_window_days=an.window_days,
        memory_metric_available=True,
        rightsizing=rec,
        analysis=an,
    )


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for res in of_type(ctx, ResourceType.RDS_INSTANCE):
        if str(res.specs.get("status", "available")).lower() in _SKIP_STATUSES:
            continue
        idle = _idle(ctx, res)
        if idle is not None:
            out.append(idle)
            continue
        an = ctx.analyses.get(res.resource_id)
        if an is None:
            continue
        finding = _rightsize(ctx, res, an)
        if finding is not None:
            out.append(finding)
    return out
