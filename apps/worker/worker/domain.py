"""Shared domain model for the SnipOps intelligence engines.

This module is the *contract* between the worker engines (discovery, ML, detectors,
IaC mapping, safety gate, remediation, ledger) and the API persistence layer.
Every engine consumes and produces these Pydantic v2 models; the API maps them 1:1
onto the SQL tables in SPEC §10.

Rules:
* Additive changes only (new optional fields with defaults). Never rename/remove a field
  another module depends on.
* All datetimes are timezone-aware UTC.
* Money is ``float`` USD inside the engines (rounded to cents only at persistence/display).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

HOURS_PER_MONTH = 730.0  # AWS billing convention for "monthly" on-demand cost


def utcnow() -> datetime:
    return datetime.now(UTC)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, use_enum_values=False)


# --------------------------------------------------------------------------------------
# Enumerations
# --------------------------------------------------------------------------------------


class ResourceType(StrEnum):
    EBS_VOLUME = "ebs_volume"
    EC2_INSTANCE = "ec2_instance"
    RDS_INSTANCE = "rds_instance"
    NAT_GATEWAY = "nat_gateway"
    EIP = "eip"
    EBS_SNAPSHOT = "ebs_snapshot"
    LOG_GROUP = "log_group"  # CloudWatch Logs log group


class Environment(StrEnum):
    PROD = "prod"
    STAGING = "staging"
    DEV = "dev"
    UNKNOWN = "unknown"


class FindingType(StrEnum):
    UNATTACHED_EBS = "unattached_ebs"
    GP2_TO_GP3 = "gp2_to_gp3"
    ZOMBIE_EC2 = "zombie_ec2"
    RIGHTSIZE_EC2 = "rightsize_ec2"
    BURSTY_EC2_ADVISORY = "bursty_ec2_advisory"  # advisory insight only, never a PR (SPEC §5.2)
    IDLE_RDS = "idle_rds"
    RIGHTSIZE_RDS = "rightsize_rds"
    IDLE_NAT = "idle_nat"
    UNASSOCIATED_EIP = "unassociated_eip"
    STALE_SNAPSHOT = "stale_snapshot"
    LOG_NO_RETENTION = "log_no_retention"  # log group kept forever
    NAT_GATEWAY_ENDPOINT = "nat_gateway_endpoint"  # advisory: S3/DynamoDB traffic through a NAT


class WorkloadClass(StrEnum):
    DEAD = "DEAD"
    OVERPROVISIONED = "OVERPROVISIONED"
    BURSTY_CRON = "BURSTY_CRON"
    HEALTHY = "HEALTHY"
    STATIC_WASTE = "STATIC_WASTE"  # non-compute waste (EBS/EIP/snapshot/NAT) per SPEC §10


class ActionKind(StrEnum):
    RESIZE = "resize"  # instance_type / instance_class change (in place, reversible)
    MODIFY_VOLUME_TYPE = "modify_volume_type"  # gp2 -> gp3 (in place, zero downtime)
    TEARDOWN = "teardown"  # remove resource block(s) (destructive)
    SCALE_TO_ZERO = "scale_to_zero"  # ASG desired_capacity = 0 / count = 0
    SNAPSHOT_AND_STOP_RUNBOOK = "snapshot_and_stop_runbook"  # RDS idle: manual runbook only
    BATCH_CLEANUP_RUNBOOK = "batch_cleanup_runbook"  # stale snapshots
    SET_RETENTION = "set_retention"  # CloudWatch Logs retention_in_days
    ADVISORY = "advisory"  # BURSTY_CRON: Lambda / Fargate Spot / scheduled scaling


class FindingStatus(StrEnum):
    OPEN = "open"
    PR_CREATED = "pr_created"
    MERGED = "merged"
    DISMISSED = "dismissed"
    BLOCKED_SAFETY = "blocked_safety"
    IGNORED_BY_POLICY = "ignored_by_policy"


class RiskLevel(StrEnum):
    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


# --------------------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------------------


class DiscoveredResource(_Model):
    """A normalized cloud resource (maps to ``cloud_resources``)."""

    resource_id: str  # vol-..., i-..., db identifier, nat-..., eipalloc-..., snap-...
    resource_arn: str
    resource_type: ResourceType
    region: str
    account_id: str
    name: str | None = None  # Name tag / DB identifier
    environment: Environment = Environment.UNKNOWN
    tags: dict[str, str] = Field(default_factory=dict)
    # Normalized specs. Keys by type (all optional except where noted):
    #  ec2_instance: instance_type*, vcpu*, ram_gb*, arch*, state*, az, launch_time, platform,
    #                private_ip, public_ip, asg_name, has_memory_metric, attached_volume_ids,
    #                security_group_ids, subnet_id, vpc_id, net_gbps_baseline
    #  ebs_volume:   volume_type*, size_gib*, iops, throughput, state*, az, attached_instance_id,
    #                device, delete_on_termination, encrypted, snapshot_id, create_time
    #  rds_instance: instance_class*, engine*, engine_version, vcpu, ram_gb, multi_az,
    #                storage_type, allocated_storage_gib, status*, is_replica, replica_source,
    #                endpoint_address, arch
    #  nat_gateway:  state*, vpc_id, subnet_id, public_ip, allocation_id, connectivity_type
    #  eip:          public_ip*, allocation_id*, association_id, instance_id,
    #                network_interface_id, domain
    #  ebs_snapshot: volume_id, volume_size_gib*, start_time*, state, description,
    #                parent_volume_exists*, referenced_by_amis*, storage_tier
    specs: dict[str, Any] = Field(default_factory=dict)
    monthly_cost_usd: float = 0.0
    created_at: datetime | None = None
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True)  # provider raw payload


# --------------------------------------------------------------------------------------
# Telemetry & ML
# --------------------------------------------------------------------------------------


MetricUnit = Literal["percent", "bytes", "count", "bytes_per_period", "seconds", "ops"]


class MetricSeries(_Model):
    metric: str  # e.g. "CPUUtilization", "mem_used_percent", "NetworkIn"
    namespace: str  # e.g. "AWS/EC2", "CWAgent", "AWS/RDS", "AWS/NATGateway", "AWS/EBS"
    unit: MetricUnit
    period_seconds: int = 3600
    timestamps: list[datetime]
    values: list[float]


class SeriesStats(_Model):
    """Output of ``worker.ml.stl_analyzer.analyze_series`` (SPEC §5.1)."""

    metric: str
    window_days: float
    n_points: int
    mean: float
    p50: float
    p95: float
    p99: float
    p999: float
    max: float
    min: float = 0.0
    has_periodic_spikes: bool = False  # P99.9/P50 > 4.0 and P99.9 > 50 (percent metrics)
    daily_seasonal_strength: float | None = None  # 0..1 (STL/MSTL strength of seasonality)
    weekly_seasonal_strength: float | None = None
    monthly_cycle_detected: bool = False  # FFT power around ~720h period
    monthly_cycle_power_ratio: float | None = None
    dominant_periods_hours: list[float] = Field(default_factory=list)
    spike_timestamps: list[datetime] = Field(default_factory=list)  # markers for the UI chart


class Changepoint(_Model):
    timestamp: datetime
    mean_before: float
    mean_after: float
    relative_change: float  # (after - before) / max(before, eps)


class ChangepointResult(_Model):
    """Output of ``worker.ml.changepoint.detect_changepoints`` (SPEC §5.2, PELT rbf)."""

    algorithm: str = "PELT(rbf)"
    resample_hours: int = 6
    penalty: float
    changepoints: list[Changepoint] = Field(default_factory=list)
    latest_drop: Changepoint | None = None
    days_since_latest_drop: float | None = None
    post_change_plateau_mean: float | None = None


class WorkloadAnalysis(_Model):
    """Output of ``worker.ml.changepoint.analyze_workload`` for compute/DB resources."""

    resource_id: str
    workload_class: WorkloadClass
    reasons: list[str] = Field(default_factory=list)
    stats: dict[str, SeriesStats] = Field(default_factory=dict)  # keyed by metric name
    changepoints: ChangepointResult | None = None
    window_days: float
    has_memory_metric: bool = False
    days_near_zero: float = 0.0  # trailing consecutive days with CPU near zero


class RightsizingAlternative(_Model):
    target_type: str
    hourly_usd: float
    monthly_savings_usd: float
    reason: str  # e.g. "Graviton (arm64) — separate opt-in migration"


class RightsizingRecommendation(_Model):
    """Output of ``worker.ml.pricing_optimizer.recommend_instance`` (SPEC §5.3)."""

    kind: Literal["ec2", "rds"]
    region: str
    current_type: str
    target_type: str
    current_hourly_usd: float
    target_hourly_usd: float
    current_monthly_usd: float
    target_monthly_usd: float
    monthly_savings_usd: float
    savings_pct: float
    size_steps_down: int
    memory_metric_available: bool
    constraints: dict[str, Any] = Field(default_factory=dict)  # required_vcpu, required_ram_gb, ...
    notes: list[str] = Field(default_factory=list)
    alternatives: list[RightsizingAlternative] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Findings
# --------------------------------------------------------------------------------------


class RecommendedAction(_Model):
    action: ActionKind
    summary: str  # one line, e.g. "Resize m5.2xlarge → m6i.large"
    rationale: str
    current: dict[str, Any] = Field(default_factory=dict)  # {"instance_type": "m5.2xlarge"}
    target: dict[str, Any] = Field(default_factory=dict)  # {"instance_type": "m6i.large"}
    destructive: bool = False
    automatable: bool = True  # False => runbook / advisory only (never a PR)
    pre_actions: list[str] = Field(default_factory=list)  # e.g. snapshot commands before delete
    advisories: list[str] = Field(default_factory=list)


class CandidateFinding(_Model):
    """Standardized detector output (SPEC §4)."""

    resource_id: str
    resource_type: ResourceType
    finding_type: FindingType
    workload_class: WorkloadClass
    detector: str  # e.g. "ebs.unattached", "ec2.rightsize"
    current_monthly_usd: float
    projected_monthly_usd: float
    monthly_savings_usd: float
    recommended_action: RecommendedAction
    evidence: dict[str, Any] = Field(default_factory=dict)  # detector-specific proof values
    observation_window_days: float = 90.0
    memory_metric_available: bool | None = None
    rightsizing: RightsizingRecommendation | None = None
    analysis: WorkloadAnalysis | None = None
    superseded_by: str | None = None  # finding key that makes this one moot (dedup)

    @property
    def key(self) -> str:
        return f"{self.resource_id}:{self.finding_type.value}"


# --------------------------------------------------------------------------------------
# IaC mapping
# --------------------------------------------------------------------------------------


class IacReference(_Model):
    file_path: str  # repo-relative, forward slashes
    line: int
    column: int = 1
    block_address: str | None = None  # address of the block containing the reference
    attribute: str | None = None
    expression: str  # e.g. "aws_nat_gateway.legacy_batch.id"


class PatchOp(_Model):
    """One hcl-patcher operation (mirrors the Go CLI JSON request ``ops[]`` item)."""

    op: Literal["update_attribute", "add_attribute", "remove_block", "append_block"]
    file: str  # repo-relative path
    block_type: str = "resource"  # resource | module | data | locals | "" (tfvars top level)
    block_labels: list[str] = Field(default_factory=list)  # ["aws_instance", "api_worker"]
    attr: str | None = None  # dotted path: "instance_type", "root_block_device.volume_type",
    # "worker_nodes.analytics.instance_type"
    value: str | None = None  # raw HCL expression, e.g. '"m6i.large"'
    after: str | None = None  # add_attribute placement hint


class IacMapping(_Model):
    mode: Literal["terraform", "clickops"]
    tier: Literal[1, 2, 3] | None = None
    resolver: Literal["tfstate", "ast_tags", "llm", "heuristic", "none"] = "none"
    confidence: float = 0.0
    origin_hint: Literal["terraform", "console", "kubernetes", "aws_backup", "unknown"] = "unknown"
    repo: str | None = None
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    tf_address: str | None = None  # e.g. module.app.aws_instance.worker["analytics"]
    module_dir: str | None = None
    state_key: str | None = None  # tfstate object key that contained the resource
    dependencies: list[str] = Field(default_factory=list)  # upstream addresses (tfstate)
    downstream_dependents: list[str] = Field(default_factory=list)  # addresses depending on it
    references: list[IacReference] = Field(default_factory=list)  # HCL references elsewhere
    patch_plan: list[PatchOp] = Field(default_factory=list)  # ordered; empty for clickops
    runbook_sh: str | None = None  # Verified Ops Runbook for clickops / RDS / snapshots
    reasoning: str = ""


# --------------------------------------------------------------------------------------
# Safety gate
# --------------------------------------------------------------------------------------


class SafetyBreakdownItem(_Model):
    check: str  # e.g. "downstream_tf_refs", "env_prod", "intent_guardrail"
    impact: float  # deduction applied, <= 0 (e.g. -0.08)
    detail: str
    passed: bool = True
    blocking: bool = False


class IntentEvidence(_Model):
    source: Literal["tag", "comment", "commit", "readme"]
    text: str
    location: str | None = None  # e.g. "envs/prod/dr.tf:38" or commit sha


class IntentAssessment(_Model):
    intent_risk_detected: bool = False
    risk_level: RiskLevel = RiskLevel.NONE
    flags: list[str] = Field(default_factory=list)  # e.g. ["comment:cold-standby-for-peak-sale"]
    explanation: str = ""
    evidence: list[IntentEvidence] = Field(default_factory=list)
    analyzer: Literal["regex", "regex+llm", "regex+heuristic"] = "regex"


class GraphNode(_Model):
    id: str
    type: Literal["targetResource", "dependency", "iacFile", "intent", "policy"]
    data: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] | None = None  # optional layout hint {"x","y"}


class GraphEdge(_Model):
    id: str
    source: str
    target: str
    label: str = ""
    risk: Literal["safe", "info", "warning", "blocking"] = "info"


class BlastRadiusGraph(_Model):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class RuntimeDependencySummary(_Model):
    cloudtrail_events_90d: int = 0
    cloudtrail_mutating_events_90d: int = 0
    last_activity_at: datetime | None = None
    active_target_groups: int = 0
    target_group_requests_30d: int = 0
    route53_records: int = 0
    security_group_refs: int = 0
    network_interfaces: int = 0
    cloudwatch_alarms: int = 0
    autoscaling_groups: int = 0
    route_tables: int = 0


class SafetyEvaluation(_Model):
    safety_score: float  # 0.000 .. 1.000 (SPEC §7.3)
    breakdown: list[SafetyBreakdownItem] = Field(default_factory=list)
    status: FindingStatus = FindingStatus.OPEN  # open | blocked_safety | ignored_by_policy
    blocked_reasons: list[str] = Field(default_factory=list)
    auto_pr_eligible: bool = False
    manual_pr_allowed: bool = True
    graph: BlastRadiusGraph = Field(default_factory=BlastRadiusGraph)
    intent: IntentAssessment = Field(default_factory=IntentAssessment)
    runtime: RuntimeDependencySummary = Field(default_factory=RuntimeDependencySummary)


class EvaluatedFinding(_Model):
    """A candidate finding after IaC mapping and the safety gate (maps to ``waste_findings``)."""

    candidate: CandidateFinding
    iac_mapping: IacMapping
    safety: SafetyEvaluation


# --------------------------------------------------------------------------------------
# Policy & scan orchestration
# --------------------------------------------------------------------------------------


class PolicyConfig(_Model):
    """Mirror of ``org_policies`` (SPEC §10 table 5)."""

    min_monthly_savings_usd: float = 25.0
    min_safety_score_auto_pr: float = 0.92
    min_safety_score_manual_pr: float = 0.85
    auto_pr_enabled_types: list[str] = Field(default_factory=lambda: ["gp2_to_gp3"])
    protected_tags: dict[str, str] = Field(default_factory=lambda: {"finops-ignore": "true"})
    prod_requires_manual_approval: bool = True


class ScanConfig(_Model):
    account_id: str
    regions: list[str]
    lookback_days: int = 90
    now: datetime = Field(default_factory=utcnow)
    tf_state_bucket: str | None = None
    tf_state_prefix: str = ""
    repo_full_name: str | None = None
    default_branch: str = "main"
    root_dir: str = "."
    workspace_root: str | None = None  # parent dir for ephemeral clones (default: tempdir)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    llm_enabled: bool = True
    is_demo: bool = False
    team_rules: list[dict[str, Any]] = Field(default_factory=list)  # learned "keep"/"ignore" rules


ScanStep = Literal[
    "scanning_aws",
    "running_ml",
    "mapping_iac",
    "calculating_blast_radius",
    "completed",
    "failed",
]

# progress(step, status, detail) — status: "running" | "completed" | "failed"
ProgressCallback = Callable[[ScanStep, str, dict[str, Any]], Awaitable[None]]


class ResourceMetricsSummary(_Model):
    """Stored in ``cloud_resources.metrics_summary`` (SPEC §10 table 6)."""

    window_days: float
    workload_class: WorkloadClass | None = None
    p50_cpu: float | None = None
    p95_cpu: float | None = None
    p99_cpu: float | None = None
    p999_cpu: float | None = None
    max_cpu: float | None = None
    p999_mem: float | None = None
    max_net_mb: float | None = None
    days_idle: float | None = None
    has_memory_metric: bool = False
    metrics: dict[str, SeriesStats] = Field(default_factory=dict)
    changepoints: ChangepointResult | None = None
    timeseries_preview: dict[str, list[list[Any]]] = Field(default_factory=dict)
    # ^ {"CPUUtilization": [[iso_ts, value], ...]} downsampled to <= 360 points (6h buckets)


class ScanResult(_Model):
    account_id: str
    regions: list[str]
    started_at: datetime
    finished_at: datetime
    resources: list[DiscoveredResource]
    metrics_summaries: dict[str, ResourceMetricsSummary] = Field(default_factory=dict)
    findings: list[EvaluatedFinding] = Field(default_factory=list)
    total_monthly_spend_usd: float = 0.0  # account-level (Cost Explorer), not just tracked
    tracked_monthly_spend_usd: float = 0.0
    warnings: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Remediation & ledger
# --------------------------------------------------------------------------------------


class ValidationStep(_Model):
    name: Literal[
        "terraform_fmt",
        "terraform_init",
        "terraform_validate",
        "tflint",
        "hcl_syntax",
        "hcl_references",
    ]
    status: Literal["passed", "failed", "skipped"]
    runner: Literal["docker", "local", "native"]
    duration_ms: int = 0
    output: str = ""


class ValidationReport(_Model):
    passed: bool
    runner: Literal["docker", "local", "native"]
    steps: list[ValidationStep] = Field(default_factory=list)


class PatchPreview(_Model):
    success: bool
    unified_diff: str = ""
    files_changed: list[str] = Field(default_factory=list)
    lines_changed: int = 0
    orphaned_references: list[IacReference] = Field(default_factory=list)
    error: str | None = None


class RemediationResult(_Model):
    branch_name: str
    base_branch: str
    commit_sha: str | None = None
    unified_diff: str
    files_changed: list[str] = Field(default_factory=list)
    validation: ValidationReport
    rollback_script: str
    pr_title: str
    pr_body_markdown: str
    pr_number: int | None = None
    pr_url: str | None = None
    pr_state: Literal["open", "simulated_open"] = "open"
    workspace_cleaned: bool = False


class LedgerVerification(_Model):
    verification_window: Literal["T+7d", "T+30d", "T+90d"]
    predicted_monthly_usd: float
    verified_monthly_usd: float
    variance_pct: float
    method: Literal["ce_resource_level", "ce_usage_type", "config_pricing"]
    simulated: bool = False
    proof: dict[str, Any] = Field(default_factory=dict)  # raw Cost Explorer rows + totals


# --------------------------------------------------------------------------------------
# Network dependency payload (ICloudProvider.get_network_dependencies)
# --------------------------------------------------------------------------------------


class TargetGroupDependency(_Model):
    arn: str
    name: str
    load_balancer_names: list[str] = Field(default_factory=list)
    health_check_enabled: bool = True
    target_health: str = "healthy"  # healthy | unhealthy | unused | draining | initial
    request_count_30d: int = 0
    protocol: str | None = None  # HTTP | HTTPS | TCP | TLS | UDP | TCP_UDP | GENEVE (labels the graph edge)
    port: int | None = None


class Route53RecordDependency(_Model):
    zone_id: str
    zone_name: str
    name: str
    type: str  # A | AAAA | CNAME | ALIAS
    values: list[str] = Field(default_factory=list)
    set_identifier: str | None = None
    failover: str | None = None  # PRIMARY | SECONDARY


class SecurityGroupDependency(_Model):
    group_id: str
    group_name: str
    inbound_from_groups: list[str] = Field(default_factory=list)
    referenced_by_groups: list[str] = Field(default_factory=list)


class NetworkInterfaceDependency(_Model):
    eni_id: str
    private_ip: str | None = None
    public_ip: str | None = None
    attachment_instance_id: str | None = None
    status: str = "in-use"


class AlarmDependency(_Model):
    alarm_name: str
    metric_name: str
    state: str  # OK | ALARM | INSUFFICIENT_DATA
    actions_enabled: bool = True


class AutoScalingDependency(_Model):
    name: str
    desired_capacity: int
    min_size: int
    max_size: int
    lifecycle_hooks: list[str] = Field(default_factory=list)


class RouteTableDependency(_Model):
    route_table_id: str
    vpc_id: str | None = None
    routes: list[dict[str, Any]] = Field(default_factory=list)
    associated_subnets: list[str] = Field(default_factory=list)


class NetworkDependencies(_Model):
    resource_id: str
    region: str
    target_groups: list[TargetGroupDependency] = Field(default_factory=list)
    route53_records: list[Route53RecordDependency] = Field(default_factory=list)
    security_groups: list[SecurityGroupDependency] = Field(default_factory=list)
    network_interfaces: list[NetworkInterfaceDependency] = Field(default_factory=list)
    cloudwatch_alarms: list[AlarmDependency] = Field(default_factory=list)
    autoscaling_groups: list[AutoScalingDependency] = Field(default_factory=list)
    route_tables: list[RouteTableDependency] = Field(default_factory=list)
    vpc_flow_bytes_30d: int | None = None  # from VPC Flow Logs when available
