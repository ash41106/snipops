"""EC2 detectors: zombie, over-provisioned and bursty-cron advisory (SPEC §4 row 3, §5.2)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import numpy as np

from worker.detectors import DetectionContext
from worker.detectors._common import MB, of_type, p999, r2, trailing_values
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    MetricSeries,
    ResourceType,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.ml.changepoint import CPU, MEM, NET_TOTAL
from worker.ml.pricing_optimizer import recommend_instance
from worker.ml.stl_analyzer import daily_buckets

log = logging.getLogger(__name__)

ZOMBIE_CPU_P999_MAX = 5.0
ZOMBIE_NET_MB_PER_DAY_MAX = 5.0
ZOMBIE_WINDOW_DAYS = 30
BURSTY_ACTIVE_CPU = 20.0  # an hour counts as "busy" at or above this CPU %
BURSTY_BUFFER = 1.5  # scheduled capacity must also cover ramp-up/cool-down around busy hours


def _net_series(series: dict[str, MetricSeries]) -> MetricSeries | None:
    a, b = series.get("NetworkIn"), series.get("NetworkOut")
    if a is None and b is None:
        return None
    acc: dict[Any, float] = {}
    for s in (a, b):
        if s is not None:
            for t, v in zip(s.timestamps, s.values, strict=False):
                acc[t] = acc.get(t, 0.0) + float(v)
    base = a or b
    assert base is not None
    ts = sorted(acc)
    return MetricSeries(
        metric=NET_TOTAL,
        namespace=base.namespace,
        unit="bytes_per_period",
        period_seconds=base.period_seconds,
        timestamps=ts,
        values=[acc[t] for t in ts],
    )


async def _alb_hits_30d(ctx: DetectionContext, res: DiscoveredResource) -> int | None:
    """Sum of target-group requests in 30 d; ``None`` when the dependency lookup failed."""
    try:
        deps = await ctx.cloud.get_network_dependencies(res.resource_id, res.region)
    except Exception as exc:
        log.warning("network dependency lookup failed for %s: %s", res.resource_id, exc)
        return None
    return int(sum(int(tg.get("request_count_30d", 0) or 0) for tg in deps.get("target_groups", [])))


def _zombie(
    ctx: DetectionContext, res: DiscoveredResource, an: WorkloadAnalysis, alb_hits: int
) -> CandidateFinding | None:
    series = ctx.series.get(res.resource_id, {})
    _, cpu_vals = trailing_values(series.get(CPU), ZOMBIE_WINDOW_DAYS, ctx.now)
    net = _net_series(series)
    if cpu_vals.size == 0 or net is None:
        return None
    nts, nvals = trailing_values(net, ZOMBIE_WINDOW_DAYS, ctx.now)
    if nvals.size == 0:
        return None
    _, daily_bytes = daily_buckets(nts, nvals, how="sum")
    cpu_p999 = p999(cpu_vals)
    net_mb_day = p999(daily_bytes) / MB
    if cpu_p999 >= ZOMBIE_CPU_P999_MAX or net_mb_day >= ZOMBIE_NET_MB_PER_DAY_MAX or alb_hits > 0:
        return None
    asg = res.specs.get("asg_name")
    cost = res.monthly_cost_usd
    cps = an.changepoints
    evidence: dict[str, Any] = {
        "p999_cpu_pct_30d": r2(cpu_p999),
        "p999_network_mb_per_day_30d": r2(net_mb_day),
        "alb_target_group_requests_30d": alb_hits,
        "days_near_zero": r2(an.days_near_zero),
        "window_days": r2(an.window_days),
        "asg_name": asg,
        "reasons": an.reasons,
    }
    if cps and cps.latest_drop:
        d = cps.latest_drop
        evidence["changepoint"] = {
            "timestamp": d.timestamp.isoformat(),
            "mean_before": r2(d.mean_before),
            "mean_after": r2(d.mean_after),
        }
    from worker.domain import RecommendedAction

    if asg:
        action = RecommendedAction(
            action=ActionKind.SCALE_TO_ZERO,
            summary=f"Scale Auto Scaling group {asg} to zero ({res.resource_id} is idle)",
            rationale=(
                f"P99.9 CPU {cpu_p999:.1f} % and {net_mb_day:.2f} MB/day network over the last "
                f"{ZOMBIE_WINDOW_DAYS} d with 0 load-balancer requests."
            ),
            current={"asg_name": asg, "instance_type": res.specs.get("instance_type")},
            target={"asg_name": asg, "desired_capacity": 0},
            destructive=False,
            automatable=True,
        )
    else:
        action = RecommendedAction(
            action=ActionKind.TEARDOWN,
            summary=f"Remove idle instance {res.name or res.resource_id} ({res.specs.get('instance_type')})",
            rationale=(
                f"P99.9 CPU {cpu_p999:.1f} % and {net_mb_day:.2f} MB/day network over the last "
                f"{ZOMBIE_WINDOW_DAYS} d with 0 load-balancer requests; "
                + "; ".join(an.reasons[:2])
            ),
            current={"instance_type": res.specs.get("instance_type")},
            target={"state": "removed"},
            destructive=True,
            automatable=True,
        )
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.EC2_INSTANCE,
        finding_type=FindingType.ZOMBIE_EC2,
        workload_class=WorkloadClass.DEAD,
        detector="ec2.zombie",
        current_monthly_usd=cost,
        projected_monthly_usd=0.0,
        monthly_savings_usd=cost,
        recommended_action=action,
        evidence=evidence,
        observation_window_days=an.window_days,
        memory_metric_available=an.has_memory_metric,
        analysis=an,
    )


def _replay(
    ctx: DetectionContext, res: DiscoveredResource, kind: str, current: str, target: str
) -> dict[str, Any] | None:
    """Shadow load replay of the window against the target (None when it cannot run)."""
    from worker.ml.replay import replay_rightsize

    try:
        lookup = ctx.catalog.ec2 if kind == "ec2" else ctx.catalog.rds
        cur, tgt = lookup(res.region, current), lookup(res.region, target)
        if cur is None or tgt is None:
            return None
        return replay_rightsize(
            ctx.series.get(res.resource_id, {}),
            current_type=current,
            target_type=target,
            current_spec=cur,
            target_spec=tgt,
        )
    except Exception:  # the replay is extra proof; it must never break detection
        log.exception("load replay failed for %s", res.resource_id)
        return None


def _rightsize(ctx: DetectionContext, res: DiscoveredResource, an: WorkloadAnalysis) -> CandidateFinding | None:
    from worker.domain import RecommendedAction

    cpu = an.stats.get(CPU)
    if cpu is None:
        return None
    mem = an.stats.get(MEM)
    net = an.stats.get(NET_TOTAL)
    period = 3600
    s = ctx.series.get(res.resource_id, {}).get("NetworkIn")
    if s is not None:
        period = s.period_seconds
    net_gbps = (net.p999 * 8.0 / 1e9 / period) if net else 0.0
    rec = recommend_instance(
        catalog=ctx.catalog,
        kind="ec2",
        region=res.region,
        current_type=str(res.specs.get("instance_type")),
        cpu_p999_pct=cpu.p999,
        mem_p999_pct=mem.p999 if mem else None,
        net_p999_gbps=net_gbps,
        environment=res.environment,
    )
    if rec is None:
        return None
    advisories = list(rec.notes)
    advisories += [f"Alternative: {a.target_type} — {a.reason}" for a in rec.alternatives]
    replay = _replay(ctx, res, "ec2", rec.current_type, rec.target_type)
    if replay is not None and replay.get("verdict") == "inconclusive":
        advisories.append(
            f"Load replay INCONCLUSIVE on {rec.target_type}: it has less memory and there is no memory metric. "
            "Check memory before merging."
        )
    elif replay is not None and not replay["passed"]:
        advisories.append(
            f"Load replay FAILED on {rec.target_type}: the last {replay['minutes_simulated']:,} minutes of "
            "telemetry would have saturated it. Review before merging."
        )
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.EC2_INSTANCE,
        finding_type=FindingType.RIGHTSIZE_EC2,
        workload_class=WorkloadClass.OVERPROVISIONED,
        detector="ec2.rightsize",
        current_monthly_usd=rec.current_monthly_usd,
        projected_monthly_usd=rec.target_monthly_usd,
        monthly_savings_usd=rec.monthly_savings_usd,
        recommended_action=RecommendedAction(
            action=ActionKind.RESIZE,
            summary=f"Resize {rec.current_type} → {rec.target_type}",
            rationale="; ".join(an.reasons)
            + f". {rec.target_type} still satisfies the 70 % CPU / 75 % memory headroom targets "
            f"and saves {rec.savings_pct:.0f} %.",
            current={"instance_type": rec.current_type},
            target={"instance_type": rec.target_type},
            destructive=False,
            automatable=True,
            advisories=advisories,
        ),
        evidence={
            "p999_cpu_pct": r2(cpu.p999),
            "p999_mem_pct": r2(mem.p999) if mem else None,
            "p999_network_gbps": round(net_gbps, 6),
            "window_days": r2(an.window_days),
            "required_vcpu": rec.constraints["required_vcpu"],
            "required_ram_gb": rec.constraints["required_ram_gb"],
            "size_steps_down": rec.size_steps_down,
            "savings_pct": r2(rec.savings_pct),
            **({"replay": replay} if replay is not None else {}),
        },
        observation_window_days=an.window_days,
        memory_metric_available=rec.memory_metric_available,
        rightsizing=rec,
        analysis=an,
    )


def _bursty(ctx: DetectionContext, res: DiscoveredResource, an: WorkloadAnalysis) -> CandidateFinding | None:
    from worker.domain import RecommendedAction

    cpu = an.stats.get(CPU)
    if cpu is None:
        return None
    _, vals = trailing_values(ctx.series.get(res.resource_id, {}).get(CPU), 400.0, ctx.now)
    duty = float(np.mean(vals >= BURSTY_ACTIVE_CPU)) if vals.size else 1.0
    cost = res.monthly_cost_usd
    potential = cost * max(0.0, 1.0 - min(1.0, max(duty * BURSTY_BUFFER, 0.02)))
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.EC2_INSTANCE,
        finding_type=FindingType.BURSTY_EC2_ADVISORY,
        workload_class=WorkloadClass.BURSTY_CRON,
        detector="ec2.bursty_advisory",
        current_monthly_usd=cost,
        projected_monthly_usd=cost,
        monthly_savings_usd=0.0,
        recommended_action=RecommendedAction(
            action=ActionKind.ADVISORY,
            summary=f"{res.name or res.resource_id}: periodic batch workload — do not downsize",
            rationale=(
                f"P50 CPU {cpu.p50:.1f} % but P99.9 CPU {cpu.p999:.1f} % over {an.window_days:.0f} d: a periodic "
                "burst that a smaller instance would throttle. Consider moving it to AWS Lambda, Fargate Spot "
                "or scheduled Auto Scaling so capacity exists only while the job runs."
            ),
            current={"instance_type": res.specs.get("instance_type")},
            target={"options": ["aws_lambda", "fargate_spot", "scheduled_scaling"]},
            destructive=False,
            automatable=False,
            advisories=[
                "AWS Lambda (15-minute limit) for short jobs",
                "AWS Fargate Spot for interruptible containerised batch",
                "Scheduled Auto Scaling / start-stop schedule around the job window",
            ],
        ),
        evidence={
            "p50_cpu_pct": r2(cpu.p50),
            "p999_cpu_pct": r2(cpu.p999),
            "duty_cycle": round(duty, 4),
            "monthly_cycle_detected": cpu.monthly_cycle_detected,
            "spike_timestamps": [t.isoformat() for t in cpu.spike_timestamps[:12]],
            "potential_monthly_savings_usd": r2(potential),
            "potential_basis": f"hours with CPU >= {BURSTY_ACTIVE_CPU:.0f} % x {BURSTY_BUFFER} buffer",
        },
        observation_window_days=an.window_days,
        memory_metric_available=an.has_memory_metric,
        analysis=an,
    )


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for res in of_type(ctx, ResourceType.EC2_INSTANCE):
        if res.specs.get("state") != "running":
            continue
        an = ctx.analyses.get(res.resource_id)
        if an is None:
            continue
        finding: CandidateFinding | None = None
        if an.workload_class == WorkloadClass.DEAD:
            hits = await _alb_hits_30d(ctx, res)
            if hits is not None:
                finding = _zombie(ctx, res, an, hits)
        elif an.workload_class == WorkloadClass.OVERPROVISIONED:
            finding = _rightsize(ctx, res, an)
        elif an.workload_class == WorkloadClass.BURSTY_CRON:
            finding = _bursty(ctx, res, an)
        if finding is not None:
            out.append(finding)
    return out


__all__ = ["detect", "timedelta"]
