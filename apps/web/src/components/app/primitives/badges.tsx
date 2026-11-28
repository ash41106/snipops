import { cn } from "@/lib/utils";
import type { Environment, FindingStatus, IacSummary, PrState, WorkloadClass } from "@/lib/api/types";
import { ENV_LABEL, PR_STATE_LABEL, STATUS_LABEL, WORKLOAD_LABEL, safetyText, safetyTone } from "@/lib/format";

export type Tone = "good" | "warn" | "bad" | "info" | "lilac" | "coral" | "neutral";

const TONE: Record<Tone, string> = {
  good: "bg-success/12 text-[color-mix(in_oklab,var(--success),var(--foreground)_30%)] ring-success/30",
  warn: "bg-warning/14 text-[color-mix(in_oklab,var(--warning),var(--foreground)_35%)] ring-warning/35",
  bad: "bg-danger/12 text-[color-mix(in_oklab,var(--danger),var(--foreground)_20%)] ring-danger/30",
  info: "bg-gold/25 text-[color-mix(in_oklab,var(--gold),var(--foreground)_60%)] ring-gold/50",
  lilac: "bg-lilac/25 text-[color-mix(in_oklab,var(--lilac),var(--foreground)_55%)] ring-lilac/50",
  coral: "bg-coral/14 text-[color-mix(in_oklab,var(--coral),var(--foreground)_35%)] ring-coral/35",
  neutral: "bg-foreground/5 text-muted-foreground ring-foreground/10",
};

export function Pill({
  tone = "neutral",
  className,
  children,
  title,
  mono,
}: {
  tone?: Tone;
  className?: string;
  children: React.ReactNode;
  title?: string;
  mono?: boolean;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex h-5 shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2 text-[11px] font-medium ring-1 ring-inset",
        mono && "font-mono tabular-nums",
        TONE[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

const DOT: Record<Tone, string> = {
  good: "bg-success",
  warn: "bg-warning",
  bad: "bg-danger",
  info: "bg-gold",
  lilac: "bg-lilac",
  coral: "bg-coral",
  neutral: "bg-muted-foreground",
};

export function SafetyPill({ score, className, withLabel = false }: { score: number; className?: string; withLabel?: boolean }) {
  const tone = safetyTone(score);
  const label = tone === "good" ? "Safe to PR" : tone === "warn" ? "Review" : "Blocked";
  return (
    <Pill
      tone={tone}
      mono
      className={className}
      title={`Safety score ${safetyText(score)} (green ≥ 0.85, amber 0.60–0.84, red < 0.60)`}
    >
      <span className={cn("size-1.5 rounded-full", DOT[tone])} />
      {safetyText(score)}
      {withLabel && <span className="font-sans opacity-80">· {label}</span>}
    </Pill>
  );
}

const ENV_TONE: Record<Environment, Tone> = { prod: "coral", staging: "info", dev: "lilac", unknown: "neutral" };
export function EnvBadge({ env, className }: { env: Environment; className?: string }) {
  return (
    <Pill tone={ENV_TONE[env]} className={className}>
      {ENV_LABEL[env]}
    </Pill>
  );
}

const STATUS_TONE: Record<FindingStatus, Tone> = {
  open: "info",
  pr_created: "lilac",
  merged: "good",
  dismissed: "neutral",
  blocked_safety: "bad",
  ignored_by_policy: "neutral",
};
export function StatusBadge({ status, className }: { status: FindingStatus; className?: string }) {
  return (
    <Pill tone={STATUS_TONE[status]} className={className}>
      <span className={cn("size-1.5 rounded-full", DOT[STATUS_TONE[status]])} />
      {STATUS_LABEL[status]}
    </Pill>
  );
}

const PR_TONE: Record<PrState, Tone> = {
  open: "lilac",
  simulated_open: "lilac",
  merged: "good",
  simulated_merged: "good",
  closed: "neutral",
};
export function PrStateBadge({ state, className }: { state: PrState; className?: string }) {
  return (
    <Pill tone={PR_TONE[state]} className={className}>
      {PR_STATE_LABEL[state]}
    </Pill>
  );
}

const WORKLOAD_TONE: Record<WorkloadClass, Tone> = {
  DEAD: "bad",
  OVERPROVISIONED: "warn",
  BURSTY_CRON: "lilac",
  HEALTHY: "good",
  STATIC_WASTE: "info",
};
export function WorkloadBadge({ workload, className }: { workload: WorkloadClass; className?: string }) {
  return (
    <Pill tone={WORKLOAD_TONE[workload]} className={className}>
      {WORKLOAD_LABEL[workload]}
    </Pill>
  );
}

export function iacLabel(iac: Pick<IacSummary, "mode" | "tier" | "resolver">): string {
  if (iac.mode === "clickops" || iac.tier === null) return "ClickOps Runbook";
  if (iac.tier === 1) return "TF State · Tier 1";
  if (iac.tier === 2) return "AST · Tier 2";
  return iac.resolver === "heuristic" ? "Heuristic · Tier 3" : "LLM · Tier 3";
}

export function IacBadge({ iac, className }: { iac: Pick<IacSummary, "mode" | "tier" | "resolver">; className?: string }) {
  const tone: Tone = iac.mode === "clickops" || iac.tier === null ? "warn" : iac.tier === 1 ? "good" : iac.tier === 2 ? "info" : "lilac";
  return (
    <Pill tone={tone} className={className}>
      {iacLabel(iac)}
    </Pill>
  );
}
