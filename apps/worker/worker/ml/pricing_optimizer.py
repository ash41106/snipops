"""Constrained instance rightsizing optimizer (SPEC §5.3).

Minimise hourly cost over catalog candidates subject to::

    vCPU >= P99.9cpu * vCPU_curr / 0.70
    RAM  >= P99.9mem * RAM_curr  / 0.75        (no memory metric: RAM >= 0.5 * RAM_curr)
    Net  >= 1.25 * P99.9net

Policy filters: same CPU architecture and vendor (other vendors/Graviton are returned as
``alternatives`` only), same instance line (``m``/``r``/...), current-generation targets only,
burstable (``t*``) only if the current type is burstable, <= ``max_size_steps`` size steps down
(measured as ``round(log2(vCPU_curr / vCPU_target))``), >= ``min_savings_pct`` savings.

Tie-break: EC2 prefers the newer generation. RDS prefers staying in the *current family* on a price
tie (changing the DB instance family is a larger change than changing size) and then the newer
generation, e.g. ``db.r5.8xlarge`` -> ``db.r5.4xlarge`` rather than the equally priced ``db.r6i.4xlarge``.

RAM measurement tolerance: the memory requirement is compared with a 2 % tolerance
(:data:`RAM_TOLERANCE`) because utilisation percentiles are measured, not exact (19 % of 32 GiB
needs 8.1 GiB, which an 8 GiB m6i.large serves at 76 % of the 0.75 target).
"""

from __future__ import annotations

import math
from typing import Literal

from worker.domain import (
    HOURS_PER_MONTH,
    Environment,
    RightsizingAlternative,
    RightsizingRecommendation,
)
from worker.pricing.catalog import InstanceSpec, PricingCatalog

CPU_TARGET_UTIL = 0.70
MEM_TARGET_UTIL = 0.75
NET_HEADROOM = 1.25
NO_MEMORY_RAM_FRACTION = 0.5
RAM_TOLERANCE = 0.98
MEMORY_UNAVAILABLE_NOTE = "Memory metric unavailable — constrained conservatively to <= 50% RAM reduction"


def size_steps(current: InstanceSpec, target: InstanceSpec) -> int:
    """Number of size steps ``target`` sits below ``current`` (vCPU halvings, rounded)."""
    if target.vcpu >= current.vcpu:
        return 0
    return int(round(math.log2(current.vcpu / target.vcpu)))


def _sort_key(spec: InstanceSpec, current: InstanceSpec, kind: str) -> tuple[float, int, int, str]:
    same_family = 0 if (kind == "rds" and spec.family == current.family) else 1
    return (round(spec.hourly_usd, 6), same_family, -spec.generation, spec.type)


def recommend_instance(
    *,
    catalog: PricingCatalog,
    kind: Literal["ec2", "rds"],
    region: str,
    current_type: str,
    cpu_p999_pct: float,
    mem_p999_pct: float | None,
    net_p999_gbps: float = 0.0,
    environment: Environment = Environment.UNKNOWN,
    engine: str = "postgres",
    max_size_steps: int = 2,
    min_savings_pct: float = 20.0,
) -> RightsizingRecommendation | None:
    """Cheapest compliant smaller instance, or ``None`` when no candidate saves >= ``min_savings_pct``."""
    if kind == "ec2":
        current = catalog.ec2(region, current_type)
        candidates = catalog.ec2_candidates(region)
    else:
        current = catalog.rds(region, current_type, engine)
        candidates = catalog.rds_candidates(region, engine)
    if current is None:
        return None

    cpu_frac = max(cpu_p999_pct, 0.0) / 100.0
    req_vcpu = cpu_frac * current.vcpu / CPU_TARGET_UTIL
    if mem_p999_pct is not None:
        req_ram = max(mem_p999_pct, 0.0) / 100.0 * current.ram_gb / MEM_TARGET_UTIL
    else:
        req_ram = NO_MEMORY_RAM_FRACTION * current.ram_gb
    req_net = NET_HEADROOM * max(net_p999_gbps, 0.0)

    def satisfies(c: InstanceSpec) -> bool:
        return (
            c.vcpu >= req_vcpu - 1e-9
            and c.ram_gb >= req_ram * RAM_TOLERANCE - 1e-9
            and (kind == "rds" or c.net_gbps_baseline >= req_net - 1e-9)
        )

    def base_ok(c: InstanceSpec) -> bool:
        return (
            c.type != current.type
            and c.current_generation
            and c.family_line == current.family_line
            and (current.burstable or not c.burstable)
            and c.hourly_usd < current.hourly_usd
            and 1 <= size_steps(current, c) <= max_size_steps
        )

    pool = [c for c in candidates if base_ok(c) and satisfies(c)]
    same = [c for c in pool if c.arch == current.arch and c.processor_vendor == current.processor_vendor]
    max_hourly = current.hourly_usd * (1.0 - min_savings_pct / 100.0) + 1e-12
    eligible = sorted((c for c in same if c.hourly_usd <= max_hourly), key=lambda c: _sort_key(c, current, kind))
    if not eligible:
        return None
    best = eligible[0]

    cur_monthly = current.hourly_usd * HOURS_PER_MONTH
    best_monthly = best.hourly_usd * HOURS_PER_MONTH
    alternatives: list[RightsizingAlternative] = []
    seen_class: set[str] = set()
    for c in sorted((c for c in pool if c not in same), key=lambda c: _sort_key(c, current, kind)):
        if c.hourly_usd > max_hourly:
            continue
        if c.arch != current.arch:
            label, why = "graviton", f"Graviton ({c.arch}) — separate opt-in migration"
        else:
            label, why = c.processor_vendor, f"{c.processor_vendor.upper()} ({c.arch}) — different CPU vendor, validate before adopting"
        if label in seen_class:
            continue
        seen_class.add(label)
        alternatives.append(
            RightsizingAlternative(
                target_type=c.type,
                hourly_usd=c.hourly_usd,
                monthly_savings_usd=round((current.hourly_usd - c.hourly_usd) * HOURS_PER_MONTH, 2),
                reason=why,
            )
        )

    notes: list[str] = []
    if mem_p999_pct is None:
        notes.append(MEMORY_UNAVAILABLE_NOTE)
    if best.family != current.family:
        notes.append(f"Instance family changes {current.family} → {best.family} (same architecture and vendor)")
    return RightsizingRecommendation(
        kind=kind,
        region=region,
        current_type=current.type,
        target_type=best.type,
        current_hourly_usd=current.hourly_usd,
        target_hourly_usd=best.hourly_usd,
        current_monthly_usd=cur_monthly,
        target_monthly_usd=best_monthly,
        monthly_savings_usd=cur_monthly - best_monthly,
        savings_pct=(1.0 - best.hourly_usd / current.hourly_usd) * 100.0,
        size_steps_down=size_steps(current, best),
        memory_metric_available=mem_p999_pct is not None,
        constraints={
            "required_vcpu": round(req_vcpu, 3),
            "required_ram_gb": round(req_ram, 3),
            "required_net_gbps": round(req_net, 4),
            "current_vcpu": current.vcpu,
            "current_ram_gb": current.ram_gb,
            "cpu_p999_pct": cpu_p999_pct,
            "mem_p999_pct": mem_p999_pct,
            "arch": current.arch,
            "processor_vendor": current.processor_vendor,
            "max_size_steps": max_size_steps,
            "environment": environment.value,
        },
        notes=notes,
        alternatives=alternatives,
    )
