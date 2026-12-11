/**
 * Typed mirror of the SnipOps REST contract (docs/CONTRACTS.md §4).
 * Money is USD (number, 2 dp). Timestamps are ISO-8601 UTC strings.
 */

export type Role = "admin" | "engineer" | "viewer";
export type ResourceType =
  | "ebs_volume"
  | "ec2_instance"
  | "rds_instance"
  | "nat_gateway"
  | "eip"
  | "ebs_snapshot"
  | "log_group";
export type Environment = "prod" | "staging" | "dev" | "unknown";
export type FindingType =
  | "unattached_ebs"
  | "gp2_to_gp3"
  | "zombie_ec2"
  | "rightsize_ec2"
  | "bursty_ec2_advisory"
  | "idle_rds"
  | "rightsize_rds"
  | "idle_nat"
  | "unassociated_eip"
  | "stale_snapshot"
  | "log_no_retention"
  | "nat_gateway_endpoint";
export type WorkloadClass = "DEAD" | "OVERPROVISIONED" | "BURSTY_CRON" | "HEALTHY" | "STATIC_WASTE";
export type FindingStatus =
  | "open"
  | "pr_created"
  | "merged"
  | "dismissed"
  | "blocked_safety"
  | "ignored_by_policy";
export type ActionKind =
  | "resize"
  | "modify_volume_type"
  | "teardown"
  | "scale_to_zero"
  | "snapshot_and_stop_runbook"
  | "batch_cleanup_runbook"
  | "set_retention"
  | "advisory";
export type RiskLevel = "NONE" | "LOW" | "MEDIUM" | "HIGH";
export type PrState = "open" | "merged" | "closed" | "simulated_open" | "simulated_merged";
export type JobStatus = "queued" | "running" | "completed" | "failed";
export type StepStatus = "pending" | "running" | "completed" | "failed";

export interface ListResponse<T> {
  items: T[];
  total: number;
}

export interface ApiErrorBody {
  detail: { code: string; message: string } | string;
}

// ---------------------------------------------------------------------------------------------
// Auth
// ---------------------------------------------------------------------------------------------

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
}

export interface Org {
  id: string;
  name: string;
  slug: string;
  is_demo_mode: boolean;
  billing_plan: "starter" | "growth" | "savings_share" | string;
  savings_share_pct: number;
}

export interface Session {
  access_token: string;
  token_type: "bearer";
  expires_at: string;
  user: User;
  org: Org;
  initial_scan_job_id?: string | null;
}

export interface Me {
  user: User;
  org: Org;
}

// ---------------------------------------------------------------------------------------------
// Jobs & scans
// ---------------------------------------------------------------------------------------------

export interface JobStep {
  key: string;
  label: string;
  status: StepStatus;
  started_at: string | null;
  finished_at: string | null;
  detail: Record<string, unknown> | string | null;
}

export interface Job {
  id: string;
  kind: "scan" | "remediation" | "verification" | "demo_reset";
  status: JobStatus;
  current_step: string | null;
  progress_pct: number;
  steps: JobStep[];
  result: Record<string, unknown> | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export type ScanStatus = Job;

// ---------------------------------------------------------------------------------------------
// Findings
// ---------------------------------------------------------------------------------------------

export interface ResourceRef {
  id: string;
  resource_id: string;
  resource_arn: string;
  resource_type: ResourceType;
  name: string | null;
  region: string;
  environment: Environment;
  account_id: string;
}

export interface RecommendedAction {
  action: ActionKind;
  summary: string;
  rationale: string;
  current: Record<string, unknown>;
  target: Record<string, unknown>;
  destructive: boolean;
  automatable: boolean;
  pre_actions: string[];
  advisories: string[];
}

export interface IacSummary {
  mode: "terraform" | "clickops";
  tier: 1 | 2 | 3 | null;
  resolver: "tfstate" | "ast_tags" | "llm" | "heuristic" | "none";
  file_path: string | null;
  line_start: number | null;
}

export interface FindingSummary {
  id: string;
  finding_type: FindingType;
  workload_class: WorkloadClass;
  status: FindingStatus;
  resource: ResourceRef;
  current_monthly_usd: number;
  projected_monthly_usd: number;
  monthly_savings_usd: number;
  annual_savings_usd: number;
  safety_score: number;
  auto_pr_eligible: boolean;
  manual_pr_allowed: boolean;
  iac: IacSummary;
  recommended_action: RecommendedAction;
  intent_flags: string[];
  has_pr: boolean;
  created_at: string;
  updated_at: string;
}

export interface SeriesStats {
  metric: string;
  window_days: number;
  n_points: number;
  mean: number;
  p50: number;
  p95: number;
  p99: number;
  p999: number;
  max: number;
  min: number;
  has_periodic_spikes: boolean;
  daily_seasonal_strength: number | null;
  weekly_seasonal_strength: number | null;
  monthly_cycle_detected: boolean;
  monthly_cycle_power_ratio: number | null;
  dominant_periods_hours: number[];
  spike_timestamps: string[];
}

export interface Changepoint {
  timestamp: string;
  mean_before: number;
  mean_after: number;
  relative_change: number;
}

export interface ChangepointResult {
  algorithm: string;
  resample_hours: number;
  penalty: number;
  changepoints: Changepoint[];
  latest_drop: Changepoint | null;
  days_since_latest_drop: number | null;
  post_change_plateau_mean: number | null;
}

export interface WorkloadAnalysis {
  resource_id: string;
  workload_class: WorkloadClass;
  reasons: string[];
  stats: Record<string, SeriesStats>;
  changepoints: ChangepointResult | null;
  window_days: number;
  has_memory_metric: boolean;
  days_near_zero: number;
}

export interface RightsizingAlternative {
  target_type: string;
  hourly_usd: number;
  monthly_savings_usd: number;
  reason: string;
}

export interface RightsizingRecommendation {
  kind: "ec2" | "rds";
  region: string;
  current_type: string;
  target_type: string;
  current_hourly_usd: number;
  target_hourly_usd: number;
  current_monthly_usd: number;
  target_monthly_usd: number;
  monthly_savings_usd: number;
  savings_pct: number;
  size_steps_down: number;
  memory_metric_available: boolean;
  constraints: Record<string, unknown>;
  notes: string[];
  alternatives: RightsizingAlternative[];
}

export interface SafetyBreakdownItem {
  check: string;
  impact: number;
  detail: string;
  passed: boolean;
  blocking: boolean;
}

export interface IntentEvidence {
  source: "tag" | "comment" | "commit" | "readme";
  text: string;
  location: string | null;
}

export interface IntentAssessment {
  intent_risk_detected: boolean;
  risk_level: RiskLevel;
  flags: string[];
  explanation: string;
  evidence: IntentEvidence[];
  analyzer: "regex" | "regex+llm" | "regex+heuristic";
}

export type GraphNodeType = "targetResource" | "dependency" | "iacFile" | "intent" | "policy";

export interface GraphNode {
  id: string;
  type: GraphNodeType;
  data: Record<string, unknown> & { label?: string };
  position?: { x: number; y: number } | null;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  label: string;
  risk: "safe" | "info" | "warning" | "blocking";
}

export interface BlastRadiusGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface RuntimeDependencySummary {
  cloudtrail_events_90d: number;
  cloudtrail_mutating_events_90d: number;
  last_activity_at: string | null;
  active_target_groups: number;
  target_group_requests_30d: number;
  route53_records: number;
  security_group_refs: number;
  network_interfaces: number;
  cloudwatch_alarms: number;
  autoscaling_groups: number;
  route_tables: number;
}

export interface IacReference {
  file_path: string;
  line: number;
  column: number;
  block_address: string | null;
  attribute: string | null;
  expression: string;
  removed_by_patch?: boolean;
}

export interface PatchOp {
  op: "update_attribute" | "add_attribute" | "remove_block";
  file: string;
  block_type: string;
  block_labels: string[];
  attr: string | null;
  value: string | null;
  after: string | null;
}

export interface IacMapping {
  mode: "terraform" | "clickops";
  tier: 1 | 2 | 3 | null;
  resolver: IacSummary["resolver"];
  confidence: number;
  origin_hint: "terraform" | "console" | "kubernetes" | "aws_backup" | "unknown";
  repo: string | null;
  file_path: string | null;
  line_start: number | null;
  line_end: number | null;
  tf_address: string | null;
  module_dir: string | null;
  state_key: string | null;
  dependencies: string[];
  downstream_dependents: string[];
  references: IacReference[];
  patch_plan: PatchOp[];
  runbook_sh: string | null;
  reasoning: string;
}

export interface PatchPreview {
  success: boolean;
  unified_diff: string;
  files_changed: string[];
  lines_changed: number;
  orphaned_references: IacReference[];
  error: string | null;
}

export interface ResourceDetail extends ResourceRef {
  tags: Record<string, string>;
  specs: Record<string, unknown>;
  monthly_cost_usd: number;
  metrics_summary: Record<string, unknown> | null;
}

export interface FindingDetail extends Omit<FindingSummary, "resource"> {
  resource: ResourceDetail;
  evidence: Record<string, unknown>;
  rightsizing: RightsizingRecommendation | null;
  analysis: WorkloadAnalysis | null;
  safety_breakdown: SafetyBreakdownItem[];
  blast_radius_graph: BlastRadiusGraph;
  runtime: RuntimeDependencySummary | null;
  intent: IntentAssessment | null;
  intent_explanation: string | null;
  iac_mapping: IacMapping | null;
  patch_preview: PatchPreview | null;
  runbook_sh: string | null;
  rollback_preview: string | null;
  pr: PullRequestSummary | null;
  dismissed_reason: string | null;
  requires_override: boolean;
  /** Set when no override can help: the change would break other Terraform. */
  override_blocked_reason: string | null;
}

export interface TelemetrySeries {
  metric: string;
  unit: string;
  points: [string, number][];
}

export interface TelemetryResponse {
  resource_id: string;
  window_days: number;
  series: TelemetrySeries[];
  stats: Record<string, SeriesStats>;
  changepoints: ChangepointResult | null;
  reference_lines: { metric: string; label: string; value: number }[];
  markers: { ts: string; label: string; kind: "changepoint" | "spike" }[];
}

export interface FindingFilters {
  status?: FindingStatus | "";
  finding_type?: FindingType | "";
  environment?: Environment | "";
  resource_type?: ResourceType | "";
  min_savings?: number;
  min_safety_score?: number;
  q?: string;
  sort?: "savings" | "safety" | "created";
  order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

// ---------------------------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------------------------

export interface DashboardSummary {
  monthly_cloud_spend_usd: number;
  tracked_monthly_spend_usd: number;
  identified_waste_monthly_usd: number;
  pending_pr_savings_monthly_usd: number;
  realized_verified_savings_monthly_usd: number;
  realized_verified_savings_annualized_usd: number;
  resources_count: number;
  findings_count: number;
  findings_by_status: Record<FindingStatus, number>;
  by_category: { category: "EBS" | "EC2" | "RDS" | "NAT" | "EIP" | "Snapshots"; monthly_savings_usd: number; count: number }[];
  by_environment: { environment: Environment; monthly_savings_usd: number; count: number }[];
  quick_wins: FindingSummary[];
  last_scan: ScanStatus | null;
}

// ---------------------------------------------------------------------------------------------
// Pull requests
// ---------------------------------------------------------------------------------------------

export interface ValidationStep {
  name:
    | "terraform_fmt"
    | "terraform_init"
    | "terraform_validate"
    | "tflint"
    | "hcl_syntax"
    | "hcl_references";
  status: "passed" | "failed" | "skipped";
  runner: "docker" | "local" | "native";
  duration_ms: number;
  output: string;
}

export interface ValidationReport {
  passed: boolean;
  runner: "docker" | "local" | "native";
  steps: ValidationStep[];
}

export interface PullRequestSummary {
  id: string;
  finding_id: string;
  title: string;
  repo_full_name: string;
  pr_number: number | null;
  pr_url: string | null;
  branch_name: string;
  pr_state: PrState;
  validation_passed: boolean;
  monthly_savings_usd: number;
  resource_name: string | null;
  resource_id: string;
  finding_type: FindingType;
  merged_at: string | null;
  created_at: string;
  created_by_email: string | null;
}

export interface LedgerEntry {
  id: string;
  pr_id: string;
  pr_number: number | null;
  resource_id: string;
  resource_name: string | null;
  finding_type: FindingType;
  verification_window: "T+7d" | "T+30d" | "T+90d";
  predicted_monthly_usd: number;
  verified_monthly_usd: number;
  variance_pct: number | null;
  method: "ce_resource_level" | "ce_usage_type" | "config_pricing";
  simulated: boolean;
  cost_explorer_proof: Record<string, unknown>;
  verified_at: string;
}

export interface PullRequestDetail extends PullRequestSummary {
  body_markdown: string;
  hcl_diff: string;
  rollback_script: string;
  validation: ValidationReport | null;
  validation_logs: string | null;
  files_changed: string[];
  commit_sha: string | null;
  ledger: LedgerEntry[];
}

// ---------------------------------------------------------------------------------------------
// Ledger
// ---------------------------------------------------------------------------------------------

export interface LedgerSummary {
  identified_monthly_usd: number;
  pending_pr_monthly_usd: number;
  realized_verified_monthly_usd: number;
  realized_verified_annualized_usd: number;
  savings_share_pct: number;
  savings_share_fee_annualized_usd: number;
  trend: { date: string; realized_verified_monthly_usd: number; pending_pr_monthly_usd: number }[];
}

// ---------------------------------------------------------------------------------------------
// Settings, onboarding, connections
// ---------------------------------------------------------------------------------------------

export interface Policy {
  min_monthly_savings_usd: number;
  min_safety_score_auto_pr: number;
  min_safety_score_manual_pr: number;
  auto_pr_enabled_types: FindingType[] | string[];
  protected_tags: Record<string, string>;
  prod_requires_manual_approval: boolean;
  slack_webhook_configured: boolean;
  updated_at: string | null;
}

export interface PolicyUpdate extends Omit<Policy, "slack_webhook_configured" | "updated_at"> {
  slack_webhook_url?: string | null;
  /** Server-side flag that removes a stored webhook (omitting the URL keeps the current one). */
  clear_slack_webhook?: boolean;
}

export interface AuditLog {
  id: string;
  actor_type: "user" | "system_worker" | "webhook";
  actor_email: string | null;
  action: string;
  target_id: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AwsTemplate {
  external_id: string;
  snipops_account_id: string;
  cloudformation_yaml: string;
  terraform_hcl: string;
  launch_stack_url: string;
}

export interface CloudAccount {
  id: string;
  provider: "aws" | "demo_aws";
  display_name: string;
  account_id: string;
  role_arn: string;
  regions: string[];
  tf_state_bucket: string | null;
  tf_state_prefix: string | null;
  status: "connected" | "error" | "scanning";
  last_error: string | null;
  last_scanned_at: string | null;
  created_at: string;
}

export interface GitConnection {
  id: string;
  provider: "github" | "demo_git";
  installation_id: number;
  repo_full_name: string;
  default_branch: string;
  iac_tool: string;
  root_dir: string;
  created_at: string;
}

export interface GithubCallbackResult {
  installation_id: number;
  grant: string;
  repositories: { full_name: string; default_branch: string; private: boolean }[];
}

export type ScreamStage =
  | "unavailable"
  | "available"
  | "blocked"
  | "stopping"
  | "waiting"
  | "awaiting_scan"
  | "screamed"
  | "ready"
  | "deleting"
  | "finished";

export interface ScreamState {
  supported: boolean;
  reason: string | null;
  stage: ScreamStage;
  wait_days: number;
  stop_pr_id: string | null;
  finish_pr_id: string | null;
  stopped_at: string | null;
  ends_at: string | null;
  guard_warning?: string | null;
  demo?: boolean;
}

export interface ApiToken {
  id: string;
  name: string;
  role: "viewer" | "engineer";
  expires_at: string;
  created_at?: string;
  revoked?: boolean;
}
