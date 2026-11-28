"""Unassociated Elastic IPs and stale EBS snapshots (SPEC §4 row 6)."""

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

EIP_MIN_UNASSOCIATED_DAYS = 7
SNAPSHOT_MIN_AGE_DAYS = 180


def _eip_unassociated_since(ctx: DetectionContext, eip: DiscoveredResource) -> tuple[float, bool, str]:
    """(days unassociated, is-lower-bound, basis) from CloudTrail, creation time or the 90-d horizon."""
    events = ctx.cloudtrail.get(eip.resource_id, [])
    horizon = ctx.now - timedelta(days=CLOUDTRAIL_HORIZON_DAYS)
    associations = event_times(events, {"AssociateAddress"}, not_after=ctx.now)
    releases = event_times(events, {"DisassociateAddress", "AllocateAddress"}, not_after=ctx.now)
    marks = [t for t in releases if not associations or t >= associations[-1]]
    if marks:
        since, lower, basis = marks[-1], False, "cloudtrail"
    elif (created := eip.created_at) is not None and created > horizon and not associations:
        since, lower, basis = created, False, "allocation_time"
    else:
        since, lower, basis = horizon, True, "cloudtrail_horizon"
    return (ctx.now - since).total_seconds() / 86400.0, lower, basis


def _eips(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for eip in of_type(ctx, ResourceType.EIP):
        s = eip.specs
        if s.get("association_id") or s.get("instance_id") or s.get("network_interface_id"):
            continue
        days, lower, basis = _eip_unassociated_since(ctx, eip)
        if days < EIP_MIN_UNASSOCIATED_DAYS:
            continue
        current = eip.monthly_cost_usd
        if current <= 0:
            try:
                current = ctx.catalog.public_ipv4_monthly(eip.region)
            except PricingNotFoundError:
                current = 0.0
        ip = s.get("public_ip")
        out.append(
            CandidateFinding(
                resource_id=eip.resource_id,
                resource_type=ResourceType.EIP,
                finding_type=FindingType.UNASSOCIATED_EIP,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="eip.unassociated",
                current_monthly_usd=current,
                projected_monthly_usd=0.0,
                monthly_savings_usd=current,
                recommended_action=RecommendedAction(
                    action=ActionKind.TEARDOWN,
                    summary=f"Release unassociated Elastic IP {ip or eip.resource_id}"
                    + (f" ({eip.name})" if eip.name else ""),
                    rationale=(
                        f"No association for {days:.0f}{'+' if lower else ''} days (threshold "
                        f"{EIP_MIN_UNASSOCIATED_DAYS} d); an idle public IPv4 address "
                        f"bills ${current:.2f}/month."
                    ),
                    current={"allocation_id": eip.resource_id, "public_ip": ip, "association_id": None},
                    target={"state": "released"},
                    destructive=True,
                    automatable=True,
                    advisories=[
                        "A released public IP cannot be reliably re-acquired; check DNS records and partner "
                        "allow-lists for this address first."
                    ],
                ),
                evidence={
                    "public_ip": ip,
                    "days_unassociated": r2(days),
                    "days_unassociated_is_lower_bound": lower,
                    "basis": basis,
                    "threshold_days": EIP_MIN_UNASSOCIATED_DAYS,
                    "domain": s.get("domain"),
                },
                observation_window_days=float(CLOUDTRAIL_HORIZON_DAYS),
            )
        )
    return out


def snapshot_cleanup_commands(snap: DiscoveredResource) -> tuple[list[str], str]:
    """(pre-actions, delete command) — the pre-action archives a restorable copy record."""
    sid, region = snap.resource_id, snap.region
    pre = [
        f"aws ec2 describe-snapshots --snapshot-ids {sid} --region {region} > {sid}.manifest.json",
        f"aws ec2 describe-images --filters Name=block-device-mapping.snapshot-id,Values={sid} "
        f"--region {region} --query 'length(Images)'",
    ]
    return pre, f"aws ec2 delete-snapshot --snapshot-id {sid} --region {region}"


def _snapshots(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for snap in of_type(ctx, ResourceType.EBS_SNAPSHOT):
        s = snap.specs
        if s.get("state") not in (None, "completed"):
            continue
        if s.get("parent_volume_exists", True):
            continue
        amis = list(s.get("referenced_by_amis") or [])
        if amis:
            continue
        started = as_utc(s.get("start_time")) or snap.created_at
        if started is None:
            continue
        age = (ctx.now - started).total_seconds() / 86400.0
        if age <= SNAPSHOT_MIN_AGE_DAYS:
            continue
        size = float(s.get("volume_size_gib") or 0)
        current = snap.monthly_cost_usd
        try:
            archive = ctx.catalog.snapshot_archive_monthly(snap.region, size)
        except PricingNotFoundError:
            archive = None
        pre, delete_cmd = snapshot_cleanup_commands(snap)
        advisories = ["Snapshot deletion is irreversible; the batch runbook records a manifest first."]
        if archive is not None and s.get("storage_tier") != "archive":
            advisories.append(
                f"Lower-risk alternative: move to the archive tier "
                f"(${archive:.2f}/month, 90-day minimum, restore fee)."
            )
        out.append(
            CandidateFinding(
                resource_id=snap.resource_id,
                resource_type=ResourceType.EBS_SNAPSHOT,
                finding_type=FindingType.STALE_SNAPSHOT,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="snapshot.stale",
                current_monthly_usd=current,
                projected_monthly_usd=0.0,
                monthly_savings_usd=current,
                recommended_action=RecommendedAction(
                    action=ActionKind.BATCH_CLEANUP_RUNBOOK,
                    summary=f"Delete stale snapshot {snap.name or snap.resource_id} "
                    f"({int(size)} GiB, {age:.0f} d old)",
                    rationale=(
                        f"Snapshot is {age:.0f} days old (threshold {SNAPSHOT_MIN_AGE_DAYS} d), "
                        "its parent volume "
                        f"{s.get('volume_id') or '(unknown)'} no longer exists and no AMI references it."
                    ),
                    current={
                        "snapshot_id": snap.resource_id,
                        "size_gib": int(size),
                        "storage_tier": s.get("storage_tier"),
                    },
                    target={"state": "deleted", "command": delete_cmd},
                    destructive=True,
                    automatable=False,
                    pre_actions=pre,
                    advisories=advisories,
                ),
                evidence={
                    "age_days": r2(age),
                    "threshold_days": SNAPSHOT_MIN_AGE_DAYS,
                    "parent_volume_id": s.get("volume_id"),
                    "parent_volume_exists": False,
                    "referenced_by_amis": [],
                    "size_gib": int(size),
                    "storage_tier": s.get("storage_tier"),
                    "archive_monthly_usd": r2(archive) if archive is not None else None,
                },
                observation_window_days=0.0,
            )
        )
    return out


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    return [*_eips(ctx), *_snapshots(ctx)]
