"""Scan orchestration: discovery -> telemetry -> ML -> detectors -> IaC mapping -> safety gate.

Engine modules are imported lazily inside functions so the API can boot before every engine is
installed; a missing engine surfaces as a failed scan with a clear message.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from worker.domain import (
    DiscoveredResource,
    EvaluatedFinding,
    FindingStatus,
    FindingType,
    MetricSeries,
    ProgressCallback,
    ResourceMetricsSummary,
    ResourceType,
    ScanConfig,
    ScanResult,
    ScanStep,
    WorkloadAnalysis,
    utcnow,
)
from worker.providers.base import ICloudProvider, IVCSProvider

logger = logging.getLogger(__name__)

METRIC_TYPES = {
    ResourceType.EC2_INSTANCE,
    ResourceType.RDS_INSTANCE,
    ResourceType.NAT_GATEWAY,
    ResourceType.EBS_VOLUME,
}
ANALYZED_TYPES = {ResourceType.EC2_INSTANCE, ResourceType.RDS_INSTANCE}
TELEMETRY_CONCURRENCY = 8
MAPPING_CONCURRENCY = 4
PREVIEW_BUCKET_SECONDS = 6 * 3600
PREVIEW_MAX_POINTS = 360


async def _emit(progress: ProgressCallback, step: ScanStep, status: str, detail: dict[str, Any]) -> None:
    try:
        await progress(step, status, detail)
    except Exception:  # progress reporting must never break a scan
        logger.exception("progress callback failed for step %s", step)


def downsample_6h(series: MetricSeries) -> list[list[Any]]:
    """Mean per 6-hour bucket, newest ``PREVIEW_MAX_POINTS`` buckets, as ``[iso_ts, value]``."""
    buckets: dict[int, list[float]] = defaultdict(list)
    for ts, value in zip(series.timestamps, series.values, strict=False):
        buckets[int(ts.timestamp()) // PREVIEW_BUCKET_SECONDS].append(float(value))
    keys = sorted(buckets)[-PREVIEW_MAX_POINTS:]
    out: list[list[Any]] = []
    for key in keys:
        vals = buckets[key]
        bucket_start = datetime.fromtimestamp(key * PREVIEW_BUCKET_SECONDS, tz=utcnow().tzinfo)
        out.append([bucket_start.isoformat(), round(sum(vals) / len(vals), 4)])
    return out


def build_metrics_summary(
    series: dict[str, MetricSeries], analysis: WorkloadAnalysis | None, window_days: float
) -> ResourceMetricsSummary:
    cpu = analysis.stats.get("CPUUtilization") if analysis else None
    mem = analysis.stats.get("mem_used_percent") if analysis else None
    net_values = [
        max(s.values)
        for name, s in series.items()
        if name in {"NetworkIn", "NetworkOut", "BytesOutToDestination", "BytesInFromSource"} and s.values
    ]
    return ResourceMetricsSummary(
        window_days=window_days,
        workload_class=analysis.workload_class if analysis else None,
        p50_cpu=cpu.p50 if cpu else None,
        p95_cpu=cpu.p95 if cpu else None,
        p99_cpu=cpu.p99 if cpu else None,
        p999_cpu=cpu.p999 if cpu else None,
        max_cpu=cpu.max if cpu else None,
        p999_mem=mem.p999 if mem else None,
        max_net_mb=round(max(net_values) / 1_000_000, 3) if net_values else None,
        days_idle=analysis.days_near_zero if analysis else None,
        has_memory_metric=bool(analysis.has_memory_metric) if analysis else False,
        metrics=dict(analysis.stats) if analysis else {},
        changepoints=analysis.changepoints if analysis else None,
        timeseries_preview={name: downsample_6h(s) for name, s in series.items() if s.values},
    )


INEFFECTIVE_STATUSES = {FindingStatus.BLOCKED_SAFETY, FindingStatus.IGNORED_BY_POLICY}


def apply_supersede(findings: list[EvaluatedFinding]) -> list[EvaluatedFinding]:
    """Drop a superseded finding only when the superseding finding can actually go ahead.

    E.g. gp2->gp3 on a volume whose instance has a teardown finding is moot - unless that teardown
    is blocked by the safety gate or ignored by policy, in which case the gp2->gp3 finding stays.
    """
    by_key = {f.candidate.key: f for f in findings}
    kept: list[EvaluatedFinding] = []
    for f in findings:
        sup = f.candidate.superseded_by
        winner = by_key.get(sup) if sup else None
        if winner is not None and winner.safety.status not in INEFFECTIVE_STATUSES:
            continue
        kept.append(f)
    return kept


async def run_scan(
    *,
    cloud: ICloudProvider,
    vcs: IVCSProvider | None,
    config: ScanConfig,
    progress: ProgressCallback,
) -> ScanResult:
    try:
        return await _run_scan(cloud=cloud, vcs=vcs, config=config, progress=progress)
    except Exception as exc:
        await _emit(progress, "failed", "failed", {"error": str(exc)})
        raise


async def _run_scan(
    *,
    cloud: ICloudProvider,
    vcs: IVCSProvider | None,
    config: ScanConfig,
    progress: ProgressCallback,
) -> ScanResult:
    from worker.detectors import DetectionContext, run_all_detectors
    from worker.discovery import discover_inventory
    from worker.iac import build_iac_context, map_finding
    from worker.ml.changepoint import analyze_workload
    from worker.pricing.catalog import PricingCatalog
    from worker.safety import evaluate_finding
    from worker.telemetry import fetch_resource_metrics

    started_at = utcnow()
    now = config.now
    warnings: list[str] = []
    catalog = PricingCatalog.load_default()
    window_start = now - timedelta(days=config.lookback_days)

    # ---- 1. scanning_aws: discovery + telemetry + account spend -------------------------------
    await _emit(progress, "scanning_aws", "running", {"regions": config.regions})
    resources = await discover_inventory(
        cloud, account_id=config.account_id, regions=config.regions, catalog=catalog, now=now
    )
    by_id: dict[str, DiscoveredResource] = {r.resource_id: r for r in resources}
    sem = asyncio.Semaphore(TELEMETRY_CONCURRENCY)
    series: dict[str, dict[str, MetricSeries]] = {}

    async def _fetch(resource: DiscoveredResource) -> None:
        async with sem:
            try:
                series[resource.resource_id] = await fetch_resource_metrics(
                    cloud, resource, start=window_start, end=now
                )
            except Exception as exc:
                logger.warning("telemetry failed for %s: %s", resource.resource_id, exc)
                warnings.append(f"telemetry unavailable for {resource.resource_id}: {exc}")
                series[resource.resource_id] = {}

    await asyncio.gather(*(_fetch(r) for r in resources if r.resource_type in METRIC_TYPES))

    total_spend = 0.0
    try:
        rows = await cloud.get_cost_and_usage("*", now - timedelta(days=30), now)
        total_spend = round(sum(float(r.get("amount_usd", 0.0)) for r in rows), 2)
    except Exception as exc:
        warnings.append(f"account spend unavailable: {exc}")
    tracked_spend = round(sum(r.monthly_cost_usd for r in resources), 2)
    await _emit(
        progress,
        "scanning_aws",
        "completed",
        {"resources": len(resources), "total_monthly_spend_usd": total_spend},
    )

    # ---- 2. running_ml: workload analysis + detectors ----------------------------------------
    await _emit(progress, "running_ml", "running", {})
    analyses: dict[str, WorkloadAnalysis] = {}

    async def _analyze(resource: DiscoveredResource) -> None:
        data = series.get(resource.resource_id) or {}
        if not data:
            return
        async with sem:
            try:
                analyses[resource.resource_id] = await asyncio.to_thread(
                    analyze_workload, resource, data, now=now
                )
            except Exception as exc:
                warnings.append(f"workload analysis failed for {resource.resource_id}: {exc}")

    await asyncio.gather(*(_analyze(r) for r in resources if r.resource_type in ANALYZED_TYPES))

    cloudtrail: dict[str, list[dict[str, Any]]] = {}

    async def _trail(resource: DiscoveredResource) -> None:
        async with sem:
            try:
                cloudtrail[resource.resource_id] = await cloud.lookup_cloudtrail_events(resource.resource_id, 90)
            except Exception as exc:
                warnings.append(f"cloudtrail unavailable for {resource.resource_id}: {exc}")
                cloudtrail[resource.resource_id] = []

    def _wants_trail(r: DiscoveredResource) -> bool:
        if r.resource_type in {ResourceType.EC2_INSTANCE, ResourceType.RDS_INSTANCE, ResourceType.NAT_GATEWAY}:
            return True
        if r.resource_type is ResourceType.EBS_VOLUME:
            return not r.specs.get("attached_instance_id")
        if r.resource_type is ResourceType.EIP:
            return not r.specs.get("association_id")
        return False

    await asyncio.gather(*(_trail(r) for r in resources if _wants_trail(r)))

    ctx = DetectionContext(
        cloud=cloud,
        resources=resources,
        series=series,
        analyses=analyses,
        catalog=catalog,
        now=now,
        policy=config.policy,
        cloudtrail=cloudtrail,
    )
    candidates = list(await run_all_detectors(ctx))
    await _emit(progress, "running_ml", "completed", {"candidates": len(candidates)})

    # ---- 3 + 4. IaC mapping and blast radius in an ephemeral workspace -------------------------
    findings: list[EvaluatedFinding] = []
    workspace_parent = Path(config.workspace_root) if config.workspace_root else None
    if workspace_parent:
        workspace_parent.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="snipops-scan-", dir=workspace_parent))
    try:
        await _emit(progress, "mapping_iac", "running", {})
        iac_ctx = await build_iac_context(cloud=cloud, vcs=vcs, config=config, workspace_dir=workspace)
        # Dead instances get a whole-block removal patch instead of an attribute change.
        iac_ctx.dead_resource_ids = {
            c.resource_id for c in candidates if c.finding_type is FindingType.ZOMBIE_EC2
        }
        msem = asyncio.Semaphore(MAPPING_CONCURRENCY)
        mappings: dict[str, Any] = {}

        async def _map(cand: Any) -> None:
            async with msem:
                try:
                    mappings[cand.key] = await map_finding(iac_ctx, by_id[cand.resource_id], cand)
                except Exception as exc:
                    logger.warning("IaC mapping failed for %s: %s", cand.key, exc)
                    warnings.append(f"IaC mapping failed for {cand.key}: {exc}")

        await asyncio.gather(*(_map(c) for c in candidates if c.resource_id in by_id))
        await _emit(progress, "mapping_iac", "completed", {"mapped": len(mappings)})

        await _emit(progress, "calculating_blast_radius", "running", {})
        evaluated: dict[str, EvaluatedFinding] = {}

        async def _evaluate(cand: Any) -> None:
            mapping = mappings.get(cand.key)
            if mapping is None:
                return
            async with msem:
                try:
                    safety = await evaluate_finding(
                        cloud=cloud,
                        vcs=vcs,
                        iac_ctx=iac_ctx,
                        resource=by_id[cand.resource_id],
                        finding=cand,
                        mapping=mapping,
                        policy=config.policy,
                        now=now,
                        cloudtrail_events=cloudtrail.get(cand.resource_id),
                    )
                    evaluated[cand.key] = EvaluatedFinding(candidate=cand, iac_mapping=mapping, safety=safety)
                    owner = await _owner(cand, mapping)
                    if owner is not None:
                        cand.evidence["owner"] = owner
                except Exception as exc:
                    logger.warning("safety evaluation failed for %s: %s", cand.key, exc)
                    warnings.append(f"safety evaluation failed for {cand.key}: {exc}")

        async def _owner(cand: Any, mapping: Any) -> dict[str, Any] | None:
            from worker.iac.owner import detect_owner

            try:
                return await detect_owner(
                    tags=by_id[cand.resource_id].tags,
                    repo_dir=iac_ctx.repo_dir,
                    file_path=mapping.file_path if mapping.mode == "terraform" else None,
                    vcs=vcs,
                    repo_full_name=config.repo_full_name,
                    cloudtrail_events=cloudtrail.get(cand.resource_id),
                )
            except Exception as exc:  # advisory only; never fails a finding
                logger.info("owner lookup failed for %s: %s", cand.key, exc)
                return None

        await asyncio.gather(*(_evaluate(c) for c in candidates))
        findings = apply_supersede([evaluated[c.key] for c in candidates if c.key in evaluated])
        from worker.safety.team_rules import apply_team_rules, load_repo_rules

        rules = [*load_repo_rules(iac_ctx.repo_dir, config.root_dir), *config.team_rules]
        if rules:
            matched = apply_team_rules(findings, by_id, rules, now)
            if matched:
                logger.info("team rules stood down on %d finding(s)", matched)
        await _emit(progress, "calculating_blast_radius", "completed", {"findings": len(findings)})
    finally:
        shutil.rmtree(workspace, ignore_errors=True)

    summaries = {
        r.resource_id: build_metrics_summary(series.get(r.resource_id, {}), analyses.get(r.resource_id), config.lookback_days)
        for r in resources
        if series.get(r.resource_id)
    }
    result = ScanResult(
        account_id=config.account_id,
        regions=config.regions,
        started_at=started_at,
        finished_at=utcnow(),
        resources=resources,
        metrics_summaries=summaries,
        findings=findings,
        total_monthly_spend_usd=total_spend,
        tracked_monthly_spend_usd=tracked_spend,
        warnings=warnings,
    )
    await _emit(
        progress,
        "completed",
        "completed",
        {"findings": len(findings), "resources": len(resources), "warnings": len(warnings)},
    )
    return result
