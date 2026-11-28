"""EBS detectors: unattached volumes and legacy gp2 -> gp3 (SPEC §4 rows 1-2)."""

from __future__ import annotations

import logging
from datetime import timedelta

from worker.detectors import DetectionContext
from worker.detectors._common import CLOUDTRAIL_HORIZON_DAYS, as_utc, event_times, of_type, r2
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    RecommendedAction,
    ResourceType,
    WorkloadClass,
)
from worker.pricing.catalog import PricingNotFoundError

log = logging.getLogger(__name__)

MIN_UNATTACHED_DAYS = 14
NO_ATTACH_WINDOW_DAYS = 30
PVC_ACTIVE_DAYS = 14
PVC_TAG_PREFIXES = ("kubernetes.io/created-for/pvc", "kubernetes.io/created-for/pv/name")
GP3_BASE_IOPS = 3000
GP3_BASE_MBPS = 125
GP3_MAX_IOPS = 16000
GP2_SUSTAINED_MBPS_LARGE = 250  # gp2 volumes >= 334 GiB sustain 250 MB/s
GP2_LARGE_GIB = 334
GP2_SMALL_MBPS = 128


def gp3_target(size_gib: float) -> dict[str, int | None]:
    """gp3 sizing for a gp2 volume of ``size_gib``.

    ``required_*`` is what the gp3 volume must provide to match gp2 (``max(3000, min(16000, 3*GiB))``
    IOPS; 128 MB/s up to 333 GiB, 250 MB/s from 334 GiB where gp2 sustains it). ``iops`` /
    ``throughput`` are the explicit Terraform values and are only set when the requirement exceeds the
    gp3 baseline of 3000 IOPS / 125 MB/s (128 MB/s is within baseline tolerance, never provisioned).
    """
    required_iops = int(max(GP3_BASE_IOPS, min(GP3_MAX_IOPS, 3 * size_gib)))
    required_mbps = GP2_SUSTAINED_MBPS_LARGE if size_gib >= GP2_LARGE_GIB else GP2_SMALL_MBPS
    required_mbps = max(GP3_BASE_MBPS, required_mbps)
    return {
        "required_iops": required_iops,
        "required_throughput": required_mbps,
        "iops": required_iops if required_iops > GP3_BASE_IOPS else None,
        "throughput": required_mbps if required_mbps > GP2_SMALL_MBPS else None,
    }


def snapshot_command(resource: DiscoveredResource) -> str:
    vid = resource.resource_id
    return (
        f'aws ec2 create-snapshot --volume-id {vid} --region {resource.region} '
        f'--description "SnipOps pre-delete backup of {vid}" '
        f"--tag-specifications 'ResourceType=snapshot,Tags=[{{Key=snipops:source-volume,Value={vid}}}]'"
    )


async def _unattached(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for vol in of_type(ctx, ResourceType.EBS_VOLUME):
        if vol.specs.get("state") != "available":
            continue
        events = ctx.cloudtrail.get(vol.resource_id, [])
        transitions = event_times(events, {"DetachVolume", "CreateVolume"}, not_after=ctx.now)
        attaches_30d = [
            t
            for t in event_times(events, {"AttachVolume"}, not_after=ctx.now)
            if t >= ctx.now - timedelta(days=NO_ATTACH_WINDOW_DAYS)
        ]
        horizon = ctx.now - timedelta(days=CLOUDTRAIL_HORIZON_DAYS)
        created = as_utc(vol.specs.get("create_time")) or vol.created_at
        if transitions:
            since = transitions[-1]
            lower_bound = False
        elif created is not None and created > horizon:
            since, lower_bound = created, False
        else:
            since, lower_bound = horizon, True  # no activity inside CloudTrail's 90-day horizon
        days_available = (ctx.now - since).total_seconds() / 86400.0
        if days_available < MIN_UNATTACHED_DAYS or attaches_30d:
            continue
        pvc_tag = next((k for k in vol.tags if k.startswith(PVC_TAG_PREFIXES)), None)
        if pvc_tag is not None:
            recent = event_times(events, {"AttachVolume", "DetachVolume"}, not_after=ctx.now)
            if recent and recent[-1] >= ctx.now - timedelta(days=PVC_ACTIVE_DAYS):
                continue
        try:
            size = float(vol.specs.get("size_gib", 0))
            projected = ctx.catalog.snapshot_archive_monthly(vol.region, size)
        except PricingNotFoundError:
            projected = 0.0
        current = vol.monthly_cost_usd
        savings = max(0.0, current - projected)
        cmd = snapshot_command(vol)
        evidence = {
            "state": "available",
            "days_available": r2(days_available),
            "days_available_is_lower_bound": lower_bound,
            "available_since": since.isoformat(),
            "attach_events_30d": 0,
            "size_gib": vol.specs.get("size_gib"),
            "volume_type": vol.specs.get("volume_type"),
            "iops": vol.specs.get("iops"),
            "pvc_tag": pvc_tag,
            "projected_basis": "archive-tier snapshot storage",
            "current_monthly_usd": r2(current),
            "projected_monthly_usd": r2(projected),
        }
        out.append(
            CandidateFinding(
                resource_id=vol.resource_id,
                resource_type=ResourceType.EBS_VOLUME,
                finding_type=FindingType.UNATTACHED_EBS,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="ebs.unattached",
                current_monthly_usd=current,
                projected_monthly_usd=projected,
                monthly_savings_usd=savings,
                recommended_action=RecommendedAction(
                    action=ActionKind.TEARDOWN,
                    summary=f"Snapshot then delete unattached {vol.specs.get('volume_type')} volume {vol.resource_id}",
                    rationale=(
                        f"Volume has been 'available' for {days_available:.0f} days"
                        f"{'+' if lower_bound else ''} with 0 AttachVolume events in the last "
                        f"{NO_ATTACH_WINDOW_DAYS} days. A final snapshot is kept in the archive tier."
                    ),
                    current={"volume_type": vol.specs.get("volume_type"), "size_gib": vol.specs.get("size_gib")},
                    target={"state": "deleted", "backup": "archive-tier snapshot"},
                    destructive=True,
                    automatable=True,
                    pre_actions=[cmd],
                    advisories=["Archive-tier snapshots have a 90-day minimum and a restore fee."],
                ),
                evidence=evidence,
                observation_window_days=float(CLOUDTRAIL_HORIZON_DAYS),
            )
        )
    return out


async def _gp2_to_gp3(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for vol in of_type(ctx, ResourceType.EBS_VOLUME):
        if vol.specs.get("volume_type") != "gp2":
            continue
        size = float(vol.specs.get("size_gib", 0))
        target = gp3_target(size)
        try:
            gp2 = ctx.catalog.ebs_monthly(vol.region, "gp2", size)
            gp3 = ctx.catalog.ebs_monthly(vol.region, "gp3", size, target["iops"], target["throughput"])
        except PricingNotFoundError:
            log.warning("no gp2/gp3 price for %s", vol.resource_id)
            continue
        savings = gp2 - gp3
        if savings <= 0:
            continue
        explicit = {k: target[k] for k in ("iops", "throughput") if target[k] is not None}
        attached = vol.specs.get("attached_instance_id")
        out.append(
            CandidateFinding(
                resource_id=vol.resource_id,
                resource_type=ResourceType.EBS_VOLUME,
                finding_type=FindingType.GP2_TO_GP3,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="ebs.gp2_to_gp3",
                current_monthly_usd=gp2,
                projected_monthly_usd=gp3,
                monthly_savings_usd=savings,
                recommended_action=RecommendedAction(
                    action=ActionKind.MODIFY_VOLUME_TYPE,
                    summary=f"Change {vol.resource_id} from gp2 to gp3"
                    + (f" ({', '.join(f'{k}={v}' for k, v in explicit.items())})" if explicit else ""),
                    rationale=(
                        f"gp3 costs less per GiB and matches gp2 performance "
                        f"({target['required_iops']} IOPS, {target['required_throughput']} MB/s for {size:.0f} GiB) "
                        "with zero downtime (online Elastic Volumes modification)."
                    ),
                    current={"volume_type": "gp2", "size_gib": int(size)},
                    target={"volume_type": "gp3", **explicit},
                    destructive=False,
                    automatable=True,
                ),
                evidence={
                    "size_gib": int(size),
                    "attached_instance_id": attached,
                    "required_iops": target["required_iops"],
                    "required_throughput_mbps": target["required_throughput"],
                    "explicit_iops": target["iops"],
                    "explicit_throughput": target["throughput"],
                    "gp2_monthly_usd": r2(gp2),
                    "gp3_monthly_usd": r2(gp3),
                },
                observation_window_days=0.0,
            )
        )
    return out


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    return [*await _unattached(ctx), *await _gp2_to_gp3(ctx)]
