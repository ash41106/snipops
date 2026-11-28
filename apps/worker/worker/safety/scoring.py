"""Deterministic safety score (SPEC §7.3).

``S = clip(1.0 - Σ w_k · d_k, 0.0, 1.0)`` computed in integer milli-points so threshold
comparisons (``S ≥ 0.92``) are exact. Every check yields a :class:`SafetyBreakdownItem`, including
the ones that passed (impact 0), so the UI can show the full reasoning.

Deductions:

==============================  ======  =========================================================
check                           weight  applies to
==============================  ======  =========================================================
``teardown_baseline``           -0.05   destructive / teardown-class actions
``downstream_tf_refs``          -0.40   teardown with surviving Terraform dependents (blocking)
``active_traffic``              -0.50   teardown while an ALB/NLB target or Route53 record is
                                        active (blocking)
``env_prod``                    -0.08   environment prod (tag or IaC path)
``missing_memory_metric``       -0.10   EC2/RDS rightsizing without memory telemetry
``short_observation_window``    -0.20   telemetry window < 30 days (not for ``gp2_to_gp3`` or
                                        ``stale_snapshot``: configuration-based findings)
``tier3_llm_mapping``           -0.05   IaC location resolved by the Tier-3 LLM resolver
``intent_guardrail``            -0.20   intent MEDIUM; -0.60 for HIGH (blocking). Not deducted
                                        for ``gp2_to_gp3`` (reported only)
``runtime_lookup_failed``       -0.15   teardown of a traffic-capable resource whose network
                                        dependencies could not be fetched (cannot be disproven)
==============================  ======  =========================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from worker.domain import (
    Environment,
    FindingType,
    ResourceType,
    RiskLevel,
    SafetyBreakdownItem,
)
from worker.safety.blast_radius import TRAFFIC_CAPABLE_TYPES, is_teardown_action
from worker.safety.models import PolicyInputs

W_TEARDOWN_BASELINE: Final = 50
W_DOWNSTREAM_REFS: Final = 400
W_ACTIVE_TRAFFIC: Final = 500
W_ENV_PROD: Final = 80
W_MISSING_MEMORY: Final = 100
W_SHORT_WINDOW: Final = 200
W_TIER3: Final = 50
W_INTENT_MEDIUM: Final = 200
W_INTENT_HIGH: Final = 600
W_RUNTIME_UNKNOWN: Final = 150

MIN_OBSERVATION_DAYS: Final = 30.0

RIGHTSIZE_TYPES: Final = frozenset({FindingType.RIGHTSIZE_EC2, FindingType.RIGHTSIZE_RDS})
# Intent deductions apply to utilization-driven findings (CONTRACTS §2.6); gp2→gp3 is an in-place,
# zero-downtime change whose intent result is reported but never deducted.
INTENT_EXEMPT_TYPES: Final = frozenset({FindingType.GP2_TO_GP3})


@dataclass(frozen=True, slots=True)
class ScoreResult:
    score_milli: int
    items: tuple[SafetyBreakdownItem, ...]
    teardown: bool
    intent_deducted: bool

    @property
    def safety_score(self) -> float:
        return self.score_milli / 1000.0

    @property
    def blocking_items(self) -> tuple[SafetyBreakdownItem, ...]:
        return tuple(item for item in self.items if item.blocking)


# Findings decided from configuration alone: there is no utilization window to be short.
NO_TELEMETRY_TYPES = frozenset({FindingType.GP2_TO_GP3, FindingType.STALE_SNAPSHOT})


def _item(check: str, milli: int, detail: str, *, blocking: bool = False) -> SafetyBreakdownItem:
    return SafetyBreakdownItem(
        check=check,
        impact=-milli / 1000.0,
        detail=detail,
        passed=milli == 0 and not blocking,
        blocking=blocking,
    )


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def compute_safety_score(inputs: PolicyInputs) -> ScoreResult:
    """Pure §7.3 scoring over pre-computed static / runtime / intent analysis."""
    items: list[SafetyBreakdownItem] = []
    teardown = is_teardown_action(inputs.action, inputs.destructive)

    # --- Action class ----------------------------------------------------------------
    if teardown:
        items.append(
            _item(
                "teardown_baseline",
                W_TEARDOWN_BASELINE,
                f"Destructive action ({inputs.action.value}): baseline caution.",
            )
        )
    else:
        items.append(_item("teardown_baseline", 0, f"In-place reversible action ({inputs.action.value})."))

    # --- Static Terraform dependents -------------------------------------------------
    static = inputs.static
    if teardown:
        if static.dependents:
            names = ", ".join(ref.describe() for ref in static.dependents[:5])
            more = f" (+{len(static.dependents) - 5} more)" if len(static.dependents) > 5 else ""
            items.append(
                _item(
                    "downstream_tf_refs",
                    W_DOWNSTREAM_REFS,
                    f"{_plural(len(static.dependents), 'Terraform dependent')} would break: {names}{more}.",
                    blocking=True,
                )
            )
        else:
            removed = len(static.removed_with_patch)
            suffix = f" ({_plural(removed, 'reference')} removed by the same patch)" if removed else ""
            items.append(
                _item("downstream_tf_refs", 0, f"No surviving downstream Terraform references{suffix}.")
            )
    elif static.dependents:
        items.append(
            _item(
                "downstream_tf_refs",
                0,
                f"{_plural(len(static.dependents), 'Terraform dependent')} reference the "
                "resource; unaffected by an in-place change.",
            )
        )

    # --- Runtime traffic -------------------------------------------------------------
    runtime = inputs.runtime
    if runtime is not None:
        active_tg = runtime.active_target_groups
        active_dns = runtime.active_route53_records
        if teardown and (active_tg or active_dns):
            parts = [f"target group {tg.dependency.name} ({tg.reason})" for tg in active_tg[:3]]
            parts.extend(f"Route53 {rec.dependency.name} ({rec.reason})" for rec in active_dns[:3])
            items.append(
                _item(
                    "active_traffic",
                    W_ACTIVE_TRAFFIC,
                    "Live traffic path: " + "; ".join(parts) + ".",
                    blocking=True,
                )
            )
        elif teardown and runtime.network_checked and runtime.network is not None:
            items.append(
                _item(
                    "active_traffic", 0, "No active ALB/NLB target or Route53 record points at the resource."
                )
            )
        elif active_tg or active_dns:
            items.append(
                _item(
                    "active_traffic",
                    0,
                    f"Serves traffic ({_plural(len(active_tg), 'active target group')}, "
                    f"{_plural(len(active_dns), 'Route53 record')}); in-place change keeps it in service.",
                )
            )
        network_failure = runtime.failure("network_dependencies")
        if network_failure is not None:
            if teardown and inputs.resource_type in TRAFFIC_CAPABLE_TYPES:
                items.append(
                    _item(
                        "runtime_lookup_failed",
                        W_RUNTIME_UNKNOWN,
                        f"Network dependencies unavailable ({network_failure.message}); live "
                        "traffic cannot be ruled out.",
                    )
                )
            else:
                items.append(
                    _item(
                        "runtime_lookup_failed",
                        0,
                        f"Network dependencies unavailable ({network_failure.message}).",
                    )
                )
        trail = runtime.cloudtrail
        if trail is not None:
            detail = (
                f"{trail.total_events} CloudTrail events in 90 d ({trail.mutating_events} mutating, "
                f"{trail.recent_mutating_events} in the last {trail.recent_window_days} d)."
            )
            if trail.last_mutating_event:
                detail = detail[:-1] + f"; last mutating call {trail.last_mutating_event}."
            items.append(_item("cloudtrail_activity", 0, detail))
        elif runtime.failure("cloudtrail") is not None:
            items.append(_item("cloudtrail_activity", 0, "CloudTrail lookup failed; activity not verified."))

    # --- Environment -----------------------------------------------------------------
    if inputs.environment is Environment.PROD:
        items.append(
            _item(
                "env_prod",
                W_ENV_PROD,
                f"Production resource (from {inputs.environment_source}): human review required.",
            )
        )
    else:
        items.append(_item("env_prod", 0, f"Environment {inputs.environment.value}."))

    # --- Telemetry quality -----------------------------------------------------------
    if inputs.finding_type in RIGHTSIZE_TYPES and inputs.resource_type in (
        ResourceType.EC2_INSTANCE,
        ResourceType.RDS_INSTANCE,
    ):
        if inputs.memory_metric_available is False:
            items.append(
                _item(
                    "missing_memory_metric",
                    W_MISSING_MEMORY,
                    "No memory telemetry (CWAgent mem_used_percent / FreeableMemory); "
                    "target keeps ≥50 % RAM headroom.",
                )
            )
        else:
            items.append(_item("missing_memory_metric", 0, "Memory telemetry available."))
    if inputs.finding_type in NO_TELEMETRY_TYPES:
        items.append(_item("short_observation_window", 0, "Decision does not rely on utilization telemetry."))
    elif inputs.observation_window_days < MIN_OBSERVATION_DAYS:
        items.append(
            _item(
                "short_observation_window",
                W_SHORT_WINDOW,
                f"Only {inputs.observation_window_days:.1f} days of telemetry (< "
                f"{MIN_OBSERVATION_DAYS:.0f}).",
            )
        )
    else:
        items.append(
            _item(
                "short_observation_window", 0, f"{inputs.observation_window_days:.0f}-day observation window."
            )
        )

    # --- IaC mapping quality ---------------------------------------------------------
    if inputs.mapping_mode == "terraform" and inputs.mapping_tier == 3:
        items.append(
            _item(
                "tier3_llm_mapping",
                W_TIER3,
                f"IaC location resolved by Tier 3 ({inputs.mapping_resolver}, confidence "
                f"{inputs.mapping_confidence:.2f}).",
            )
        )
    elif inputs.mapping_mode == "terraform":
        items.append(
            _item(
                "tier3_llm_mapping", 0, f"Tier {inputs.mapping_tier} mapping via {inputs.mapping_resolver}."
            )
        )
    else:
        items.append(_item("tier3_llm_mapping", 0, "Not managed by Terraform (ClickOps runbook)."))

    # --- Intent guardrail ------------------------------------------------------------
    intent_deducted = False
    if inputs.intent is not None:
        assessment = inputs.intent.assessment
        level = assessment.risk_level
        cite = assessment.explanation or ", ".join(assessment.flags)
        if inputs.finding_type in INTENT_EXEMPT_TYPES:
            items.append(
                _item(
                    "intent_guardrail",
                    0,
                    f"Intent {level.value} ({assessment.analyzer}) reported, not "
                    "deducted: in-place gp2→gp3 change."
                    + (f" {cite}" if level is not RiskLevel.NONE else ""),
                )
            )
        elif level is RiskLevel.HIGH:
            intent_deducted = True
            items.append(
                _item(
                    "intent_guardrail",
                    W_INTENT_HIGH,
                    f"Intent HIGH ({assessment.analyzer}): {cite}",
                    blocking=True,
                )
            )
        elif level is RiskLevel.MEDIUM:
            intent_deducted = True
            items.append(
                _item("intent_guardrail", W_INTENT_MEDIUM, f"Intent MEDIUM ({assessment.analyzer}): {cite}")
            )
        else:
            items.append(
                _item(
                    "intent_guardrail",
                    0,
                    f"Intent {level.value} ({assessment.analyzer}); coverage: {inputs.intent.coverage}.",
                )
            )

    total = sum(round(-item.impact * 1000) for item in items)
    score = max(0, min(1000, 1000 - total))
    return ScoreResult(
        score_milli=score, items=tuple(items), teardown=teardown, intent_deducted=intent_deducted
    )
