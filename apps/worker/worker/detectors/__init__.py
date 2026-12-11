"""Deterministic waste detectors (SPEC §4) and the detection orchestrator (CONTRACTS §2.4).

``run_all_detectors`` runs every detector module, then applies the cross-detector rules:

* findings with duplicate keys (``resource_id:finding_type``) are collapsed (first wins);
* ``BURSTY_CRON`` workloads never yield a resize, and RDS never yields a ``TEARDOWN``;
* findings below ``policy.min_monthly_savings_usd`` are dropped, except advisories (savings 0),
  unassociated Elastic IPs (a fixed per-address fee that is always below the default threshold but
  is pure, zero-risk waste) and findings whose finding type reaches the threshold *in aggregate*
  (batchable fixes such as gp2 -> gp3 across a fleet: each volume saves little, the batch a lot);
* gp2 -> gp3 on a volume attached to an instance with a teardown / scale-to-zero finding (or on a
  volume that is itself flagged unattached for deletion), and EIP
  findings for an address that an idle-NAT finding already removes, are marked ``superseded_by``.
  Superseded findings are returned (for transparency) and callers exclude them.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    MetricSeries,
    PolicyConfig,
    ResourceType,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.pricing.catalog import PricingCatalog
from worker.providers.base import ICloudProvider

log = logging.getLogger(__name__)

# Finding types that are never removed by the minimum-savings filter.
MIN_SAVINGS_EXEMPT_TYPES: frozenset[FindingType] = frozenset({FindingType.UNASSOCIATED_EIP})
_INSTANCE_REMOVAL_ACTIONS: frozenset[ActionKind] = frozenset({ActionKind.TEARDOWN, ActionKind.SCALE_TO_ZERO})


@dataclass
class DetectionContext:
    cloud: ICloudProvider
    resources: list[DiscoveredResource]
    series: dict[str, dict[str, MetricSeries]]  # resource_id -> metric -> series
    analyses: dict[str, WorkloadAnalysis]  # compute/DB resources only
    catalog: PricingCatalog
    now: datetime
    policy: PolicyConfig = field(default_factory=PolicyConfig)
    cloudtrail: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # resource_id -> events (90 d)


Detector = Callable[[DetectionContext], Awaitable[list[CandidateFinding]]]


def _detectors() -> list[tuple[str, Detector]]:
    from worker.detectors import ebs, ec2, eip_snapshots, hidden_tax, nat, rds

    return [
        ("ebs", ebs.detect),
        ("ec2", ec2.detect),
        ("rds", rds.detect),
        ("nat", nat.detect),
        ("eip_snapshots", eip_snapshots.detect),
        ("hidden_tax", hidden_tax.detect),
    ]


def _is_advisory(f: CandidateFinding) -> bool:
    return f.recommended_action.action == ActionKind.ADVISORY and f.monthly_savings_usd <= 0.0


def _violates_hard_rules(f: CandidateFinding, ctx: DetectionContext) -> str | None:
    action = f.recommended_action.action
    if f.resource_type == ResourceType.RDS_INSTANCE and action == ActionKind.TEARDOWN:
        return "RDS must never receive a teardown recommendation"
    an = ctx.analyses.get(f.resource_id)
    if action == ActionKind.RESIZE and an is not None and an.workload_class == WorkloadClass.BURSTY_CRON:
        return "BURSTY_CRON workloads are never resized"
    return None


def apply_rules(findings: list[CandidateFinding], ctx: DetectionContext) -> list[CandidateFinding]:
    """Dedup, hard safety rules, minimum-savings filter and supersede marking (pure function)."""
    seen: set[str] = set()
    valid: list[CandidateFinding] = []
    for f in findings:
        if f.key in seen:
            log.debug("dropping duplicate finding %s", f.key)
            continue
        seen.add(f.key)
        if (why := _violates_hard_rules(f, ctx)) is not None:
            log.error("dropping %s from %s: %s", f.key, f.detector, why)
            continue
        valid.append(f)

    threshold = ctx.policy.min_monthly_savings_usd
    type_totals: dict[FindingType, float] = {}
    for f in valid:
        type_totals[f.finding_type] = type_totals.get(f.finding_type, 0.0) + max(0.0, f.monthly_savings_usd)
    kept: list[CandidateFinding] = []
    for f in valid:
        if (
            not _is_advisory(f)
            and f.finding_type not in MIN_SAVINGS_EXEMPT_TYPES
            and f.monthly_savings_usd < threshold
            and (f.monthly_savings_usd <= 0.0 or type_totals[f.finding_type] < threshold)
        ):
            log.info("dropping %s: savings %.2f < %.2f", f.key, f.monthly_savings_usd, threshold)
            continue
        kept.append(f)

    removed_instances = {
        f.resource_id: f.key
        for f in kept
        if f.resource_type == ResourceType.EC2_INSTANCE
        and f.recommended_action.action in _INSTANCE_REMOVAL_ACTIONS
    }
    deleted_volumes = {f.resource_id: f.key for f in kept if f.finding_type == FindingType.UNATTACHED_EBS}
    by_id = {r.resource_id: r for r in ctx.resources}
    nat_eips: dict[str, str] = {}
    for f in kept:
        if f.finding_type == FindingType.IDLE_NAT and (alloc := f.evidence.get("eip_allocation_id")):
            nat_eips[str(alloc)] = f.key

    out: list[CandidateFinding] = []
    for f in kept:
        sup: str | None = None
        if f.finding_type == FindingType.GP2_TO_GP3:
            vol = by_id.get(f.resource_id)
            host = (vol.specs.get("attached_instance_id") if vol else None) or f.evidence.get(
                "attached_instance_id"
            )
            if f.resource_id in deleted_volumes:
                sup = deleted_volumes[f.resource_id]  # the volume itself is being deleted
            elif host and host in removed_instances:
                sup = removed_instances[str(host)]
        elif f.finding_type == FindingType.UNASSOCIATED_EIP and f.resource_id in nat_eips:
            sup = nat_eips[f.resource_id]
        out.append(f.model_copy(update={"superseded_by": sup}) if sup else f)
    return out


async def run_all_detectors(ctx: DetectionContext) -> list[CandidateFinding]:
    """Run every detector; a failing detector is logged and skipped so the scan still completes."""
    raw: list[CandidateFinding] = []
    for name, detect in _detectors():
        try:
            found = await detect(ctx)
        except Exception:
            log.exception("detector %s failed", name)
            continue
        log.info("detector %s produced %d candidate(s)", name, len(found))
        raw.extend(found)
    return apply_rules(raw, ctx)


__all__ = ["MIN_SAVINGS_EXEMPT_TYPES", "DetectionContext", "Detector", "apply_rules", "run_all_detectors"]
