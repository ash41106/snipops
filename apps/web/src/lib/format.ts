import { formatDistanceToNowStrict, format as fmtDate } from "date-fns";
import type { Environment, FindingStatus, FindingType, PrState, ResourceType, WorkloadClass } from "@/lib/api/types";

const full = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 2 });
const whole = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  notation: "compact",
  maximumFractionDigits: 1,
});

export const usd = (n: number | null | undefined, opts: { compact?: boolean; whole?: boolean } = {}): string => {
  if (n === null || n === undefined || Number.isNaN(n)) return "—";
  if (opts.compact) return compact.format(n);
  // "whole" drops cents only from $10 up, so small savings like $0.40 never read as $0.
  return (opts.whole && Math.abs(n) >= 10 ? whole : full).format(n);
};
export const moneyDigits = (n: number): number => (n !== 0 && Math.abs(n) < 10 ? 2 : 0);

export const usdCompact = (n: number | null | undefined) => usd(n, { compact: true });

export const pct = (n: number | null | undefined, digits = 1): string =>
  n === null || n === undefined || Number.isNaN(n) ? "—" : `${n.toFixed(digits)}%`;

export const safetyText = (s: number): string => s.toFixed(3);

export type SafetyTone = "good" | "warn" | "bad";
export const safetyTone = (s: number): SafetyTone => (s >= 0.85 ? "good" : s >= 0.6 ? "warn" : "bad");

export const relTime = (iso: string | null | undefined): string => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return `${formatDistanceToNowStrict(d)} ago`;
};
export const dateTime = (iso: string | null | undefined): string =>
  iso ? fmtDate(new Date(iso), "MMM d, yyyy HH:mm") : "—";
export const shortDate = (iso: string): string => fmtDate(new Date(iso), "MMM d");

export const RESOURCE_LABEL: Record<ResourceType, string> = {
  ebs_volume: "EBS Volume",
  ec2_instance: "EC2 Instance",
  rds_instance: "RDS Instance",
  nat_gateway: "NAT Gateway",
  eip: "Elastic IP",
  ebs_snapshot: "EBS Snapshot",
  log_group: "Log Group",
};

export const FINDING_LABEL: Record<FindingType, string> = {
  unattached_ebs: "Unattached EBS volume",
  gp2_to_gp3: "gp2 → gp3 migration",
  zombie_ec2: "Zombie EC2 instance",
  rightsize_ec2: "EC2 rightsizing",
  bursty_ec2_advisory: "Bursty EC2 advisory",
  idle_rds: "Idle RDS instance",
  rightsize_rds: "RDS rightsizing",
  idle_nat: "Idle NAT gateway",
  unassociated_eip: "Unassociated Elastic IP",
  stale_snapshot: "Stale EBS snapshot",
  log_no_retention: "Logs kept forever",
  nat_gateway_endpoint: "NAT traffic without gateway endpoint",
};

export const ENV_LABEL: Record<Environment, string> = { prod: "prod", staging: "staging", dev: "dev", unknown: "unknown" };

export const STATUS_LABEL: Record<FindingStatus, string> = {
  open: "Open",
  pr_created: "PR created",
  merged: "Merged",
  dismissed: "Dismissed",
  blocked_safety: "Blocked · safety",
  ignored_by_policy: "Ignored by policy",
};

export const WORKLOAD_LABEL: Record<WorkloadClass, string> = {
  DEAD: "Dead",
  OVERPROVISIONED: "Over-provisioned",
  BURSTY_CRON: "Bursty / cron",
  HEALTHY: "Healthy",
  STATIC_WASTE: "Static waste",
};

export const PR_STATE_LABEL: Record<PrState, string> = {
  open: "Open",
  merged: "Merged",
  closed: "Closed",
  simulated_open: "Open (simulated)",
  simulated_merged: "Merged (simulated)",
};

export const metricLabel = (m: string): string => {
  const map: Record<string, string> = {
    cpu: "CPU utilization",
    cpu_utilization: "CPU utilization",
    memory: "Memory utilization",
    mem: "Memory utilization",
    network: "Network throughput",
    net: "Network throughput",
    connections: "Connections",
    database_connections: "DB connections",
  };
  return map[m.toLowerCase()] ?? m.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
};

/** A metric value with its unit's scale applied: byte counts become KB / MB / GB. */
export const metricValue = (v: number | null | undefined, unit = "", digits = 2): string => {
  if (v === null || v === undefined) return "—";
  if (!/bytes/i.test(unit)) return v.toFixed(digits);
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = v;
  let i = 0;
  while (Math.abs(n) >= 1000 && i < units.length - 1) {
    n /= 1000;
    i += 1;
  }
  return `${n.toFixed(i === 0 || Math.abs(n) >= 100 ? 0 : 1)} ${units[i]}`;
};
