"""Idle NAT Gateway detector (SPEC §4 row 5).

A NAT gateway is idle when ``BytesOutToDestination``, ``BytesInFromSource`` and
``ActiveConnectionCount`` are all zero for >= :data:`IDLE_MIN_DAYS` consecutive days. The
recommendation removes the NAT gateway, its Elastic IP and the routes that target it.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from worker.detectors import DetectionContext
from worker.detectors._common import of_type, r2, trailing_run_days, trailing_values
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    RecommendedAction,
    ResourceType,
    WorkloadClass,
)
from worker.ml.stl_analyzer import daily_buckets
from worker.pricing.catalog import PricingNotFoundError

log = logging.getLogger(__name__)

IDLE_MIN_DAYS = 14
LOOKBACK_DAYS = 90.0
NAT_METRICS = ("BytesOutToDestination", "BytesInFromSource", "ActiveConnectionCount")
GB = 1e9


def _idle_days(ctx: DetectionContext, res: DiscoveredResource) -> tuple[int, int, float] | None:
    """(trailing all-zero days, observed days, bytes in the last 30 d); ``None`` without telemetry."""
    series = ctx.series.get(res.resource_id, {})
    per_day: dict[Any, float] = {}
    observed: set[Any] = set()
    bytes_30d = 0.0
    for metric in NAT_METRICS:
        ts, vals = trailing_values(series.get(metric), LOOKBACK_DAYS, ctx.now)
        if vals.size == 0:
            return None  # all three metrics are required to prove idleness
        days, sums = daily_buckets(ts, np.abs(vals).tolist(), how="sum")
        for d, v in zip(days, sums, strict=True):
            per_day[d] = per_day.get(d, 0.0) + float(v)
            observed.add(d)
        if metric != "ActiveConnectionCount":
            t30, v30 = trailing_values(series.get(metric), 30.0, ctx.now)
            bytes_30d += float(np.sum(v30)) if t30 else 0.0
    ordered = sorted(per_day)
    run = trailing_run_days(ordered, [per_day[d] <= 0.0 for d in ordered])
    return run, len(observed), bytes_30d


async def _routes(ctx: DetectionContext, res: DiscoveredResource) -> tuple[list[dict[str, Any]], bool]:
    try:
        deps = await ctx.cloud.get_network_dependencies(res.resource_id, res.region)
    except Exception as exc:
        log.warning("network dependency lookup failed for %s: %s", res.resource_id, exc)
        return [], False
    out: list[dict[str, Any]] = []
    for rt in deps.get("route_tables", []) or []:
        for route in rt.get("routes", []) or []:
            if route.get("target") == res.resource_id or route.get("nat_gateway_id") == res.resource_id:
                out.append(
                    {
                        "route_table_id": rt.get("route_table_id"),
                        "vpc_id": rt.get("vpc_id"),
                        "destination": route.get("destination") or route.get("destination_cidr_block"),
                        "associated_subnets": list(rt.get("associated_subnets", []) or []),
                    }
                )
    return out, True


def _eip_of(ctx: DetectionContext, res: DiscoveredResource) -> DiscoveredResource | None:
    alloc = res.specs.get("allocation_id")
    if not alloc:
        return None
    return next(
        (r for r in ctx.resources if r.resource_type == ResourceType.EIP and r.resource_id == alloc), None
    )


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for res in of_type(ctx, ResourceType.NAT_GATEWAY):
        if res.specs.get("state") not in (None, "available"):
            continue
        idle = _idle_days(ctx, res)
        if idle is None:
            continue
        run, observed_days, bytes_30d = idle
        if run < IDLE_MIN_DAYS:
            continue
        alloc = res.specs.get("allocation_id")
        eip = _eip_of(ctx, res)
        public = res.specs.get("connectivity_type", "public") == "public"
        try:
            eip_cost = (
                eip.monthly_cost_usd
                if eip
                else (ctx.catalog.public_ipv4_monthly(res.region) if alloc else 0.0)
            )
            per_gb = ctx.catalog.nat_per_gb(res.region)
        except PricingNotFoundError:
            eip_cost, per_gb = 0.0, 0.0
        nat_cost = res.monthly_cost_usd + bytes_30d / GB * per_gb
        current = nat_cost + (eip_cost if public else 0.0)
        routes, deps_ok = await _routes(ctx, res)
        lower_bound = run >= observed_days
        subnets = sorted({s for r in routes for s in r["associated_subnets"]})
        removed = [res.resource_id] + ([str(alloc)] if alloc else [])
        out.append(
            CandidateFinding(
                resource_id=res.resource_id,
                resource_type=ResourceType.NAT_GATEWAY,
                finding_type=FindingType.IDLE_NAT,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="nat.idle",
                current_monthly_usd=current,
                projected_monthly_usd=0.0,
                monthly_savings_usd=current,
                recommended_action=RecommendedAction(
                    action=ActionKind.TEARDOWN,
                    summary=f"Remove idle NAT gateway {res.name or res.resource_id}"
                    + (f", its Elastic IP {alloc}" if alloc else "")
                    + (f" and {len(routes)} route(s) targeting it" if routes else ""),
                    rationale=(
                        f"0 bytes in/out and 0 active connections for {run}{'+' if lower_bound else ''} "
                        f"consecutive days (threshold {IDLE_MIN_DAYS} d). The gateway bills "
                        f"${res.monthly_cost_usd:.2f}/month in hourly charges"
                        + (f" plus ${eip_cost:.2f}/month for its public IPv4 address." if alloc else ".")
                    ),
                    current={
                        "nat_gateway_id": res.resource_id,
                        "allocation_id": alloc,
                        "vpc_id": res.specs.get("vpc_id"),
                    },
                    target={"state": "removed", "removed_resources": removed, "routes_pruned": len(routes)},
                    destructive=True,
                    automatable=True,
                    advisories=[
                        "Private subnets routed through this gateway lose internet egress; recreate it from "
                        "Terraform (git revert) if a workload returns.",
                        "Releasing the Elastic IP gives the public address back to AWS; "
                        "it cannot be reclaimed.",
                    ],
                ),
                evidence={
                    "zero_traffic_days": run,
                    "zero_traffic_days_is_lower_bound": lower_bound,
                    "threshold_days": IDLE_MIN_DAYS,
                    "bytes_processed_30d": int(bytes_30d),
                    "vpc_id": res.specs.get("vpc_id"),
                    "subnet_id": res.specs.get("subnet_id"),
                    "eip_allocation_id": alloc,
                    "eip_public_ip": res.specs.get("public_ip"),
                    "eip_monthly_usd": r2(eip_cost),
                    "nat_monthly_usd": r2(nat_cost),
                    "routes": routes,
                    "routed_subnets": subnets,
                    "route_lookup_ok": deps_ok,
                },
                observation_window_days=float(observed_days),
            )
        )
    return out
