"""Internal value objects shared by the safety-gate modules.

These immutable dataclasses carry intermediate results between the deterministic runtime and
static dependency analysis (:mod:`worker.safety.blast_radius`), the intent guardrail
(:mod:`worker.safety.intent_guardrail`), the scoring and policy engines
(:mod:`worker.safety.scoring`, :mod:`worker.safety.policy`)
and the React Flow graph builder. Only :class:`worker.domain.SafetyEvaluation` (and the domain
models it embeds) leaves the package.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from worker.domain import (
    ActionKind,
    Environment,
    FindingStatus,
    FindingType,
    IntentAssessment,
    NetworkDependencies,
    ResourceType,
    RiskLevel,
    Route53RecordDependency,
    RuntimeDependencySummary,
    SafetyBreakdownItem,
    TargetGroupDependency,
)

LookupSource = Literal[
    "network_dependencies",
    "cloudtrail",
    "repository_file",
    "commit_history",
    "intent_analysis",
]

DependentSource = Literal["hcl_reference", "tfstate"]

LlmStatus = Literal["used", "disabled", "no_evidence", "failed", "scrubber_unavailable"]


@dataclass(frozen=True, slots=True)
class LookupFailure:
    """A dependency or evidence lookup that failed (the gate degrades conservatively)."""

    source: LookupSource
    message: str


# --------------------------------------------------------------------------------------
# Runtime (live cloud) dependencies
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TargetGroupStatus:
    dependency: TargetGroupDependency
    active: bool
    reason: str


@dataclass(frozen=True, slots=True)
class Route53Status:
    dependency: Route53RecordDependency
    active: bool
    matched_values: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class CloudTrailActivity:
    total_events: int
    mutating_events: int
    recent_mutating_events: int
    recent_window_days: int
    last_activity_at: datetime | None
    last_mutating_at: datetime | None
    last_mutating_event: str | None
    event_counts: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class RuntimeAnalysis:
    resource_id: str
    network: NetworkDependencies | None
    network_checked: bool  # False when the lookup is not applicable (EBS snapshots)
    target_groups: tuple[TargetGroupStatus, ...] = ()
    route53_records: tuple[Route53Status, ...] = ()
    cloudtrail: CloudTrailActivity | None = None
    endpoints: tuple[str, ...] = ()  # normalized IPs / DNS names used for Route53 matching
    failures: tuple[LookupFailure, ...] = ()
    notes: tuple[str, ...] = ()  # lenient-parse notes (malformed provider items that were dropped)
    summary: RuntimeDependencySummary = field(default_factory=RuntimeDependencySummary)

    @property
    def active_target_groups(self) -> tuple[TargetGroupStatus, ...]:
        return tuple(tg for tg in self.target_groups if tg.active)

    @property
    def active_route53_records(self) -> tuple[Route53Status, ...]:
        return tuple(rec for rec in self.route53_records if rec.active)

    def failure(self, source: LookupSource) -> LookupFailure | None:
        for item in self.failures:
            if item.source == source:
                return item
        return None


# --------------------------------------------------------------------------------------
# Static (Terraform) dependencies
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DependentRef:
    """A Terraform block that depends on the target (HCL reference and/or tfstate edge)."""

    key: str  # dedup key (normalized block address or file:line)
    address: str | None  # e.g. "output.legacy_bastion_ip", "aws_route.private_nat"
    file_path: str | None
    line: int | None
    expression: str | None  # e.g. "aws_eip.legacy_bastion.public_ip"
    accessed_attribute: str | None  # e.g. "public_ip"
    container_attribute: str | None  # attribute holding the expression, e.g. "value"
    sources: tuple[DependentSource, ...]
    removed_by_patch: bool

    @property
    def location(self) -> str | None:
        if self.file_path and self.line:
            return f"{self.file_path}:{self.line}"
        return self.file_path

    def describe(self) -> str:
        name = self.address or self.expression or self.key
        location = self.location
        if location and location != name:
            return f"{name} ({location})"
        return name


@dataclass(frozen=True, slots=True)
class StaticAnalysis:
    managed: bool  # mapping.mode == "terraform"
    target_address: str | None
    dependents: tuple[DependentRef, ...] = ()  # would break on teardown
    removed_with_patch: tuple[DependentRef, ...] = ()  # removed by the same patch plan
    upstream: tuple[str, ...] = ()  # tfstate dependencies[] of the target
    upstream_removed_with_patch: frozenset[str] = frozenset()
    patch_removed_addresses: tuple[str, ...] = ()


# --------------------------------------------------------------------------------------
# Intent guardrail
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntentOutcome:
    assessment: IntentAssessment
    regex_level: RiskLevel
    strong_signal_in_text: bool  # strong keyword found in a comment or commit (LLM floor rule)
    coverage: str  # e.g. "3 tags, 2 comments near envs/prod/dr.tf:23-61, 5 commits"
    failures: tuple[LookupFailure, ...] = ()
    llm_status: LlmStatus = "disabled"


# --------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PolicyInputs:
    """Everything the pure scoring engine needs (no providers, no I/O)."""

    resource_id: str
    resource_type: ResourceType
    environment: Environment
    environment_source: str  # "tag", "path", "tag+path" or "unknown"
    tags: Mapping[str, str]
    finding_type: FindingType
    action: ActionKind
    action_summary: str
    destructive: bool
    automatable: bool
    memory_metric_available: bool | None
    observation_window_days: float
    mapping_mode: Literal["terraform", "clickops"]
    mapping_tier: int | None
    mapping_resolver: str
    mapping_address: str | None
    mapping_file: str | None
    mapping_line: int | None
    mapping_confidence: float
    patch_op_count: int
    static: StaticAnalysis
    runtime: RuntimeAnalysis | None  # None when skipped (resource excluded by policy)
    intent: IntentOutcome | None  # None when skipped (resource excluded by policy)


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    safety_score: float
    score_milli: int
    breakdown: tuple[SafetyBreakdownItem, ...]
    status: FindingStatus
    blocked_reasons: tuple[str, ...]
    auto_pr_eligible: bool
    manual_pr_allowed: bool
    teardown: bool
    intent_deducted: bool
    protected_tag: tuple[str, str] | None
    auto_pr_reasons: tuple[str, ...] = ()
