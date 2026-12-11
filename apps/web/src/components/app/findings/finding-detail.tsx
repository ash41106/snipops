"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowLeft, ArrowUpRight, Ban, GitPullRequest, ShieldAlert, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  EnvBadge,
  ErrorState,
  GlassPanel,
  IacBadge,
  JobProgress,
  PanelHeader,
  Pill,
  PrStateBadge,
  SafetyPill,
  StatusBadge,
  WorkloadBadge,
  blackPill,
  errorMessage,
} from "@/components/app/primitives";
import { ScreamCard } from "@/components/app/findings/scream-card";
import { BlastTab } from "@/components/app/workbench/blast-tab";
import { PatchTab } from "@/components/app/workbench/patch-tab";
import { TelemetryTab } from "@/components/app/workbench/telemetry-tab";
import { isTypingTarget } from "@/hooks/use-shortcuts";
import { api } from "@/lib/api/client";
import type { FindingDetail } from "@/lib/api/types";
import { FINDING_LABEL, RESOURCE_LABEL, pct, relTime, usd } from "@/lib/format";
import { qk, useFinding, useJob, useMe } from "@/lib/queries";
import { cn } from "@/lib/utils";

const TABS = [
  { value: "telemetry", label: "Telemetry & ML" },
  { value: "blast", label: "Blast radius & safety" },
  { value: "patch", label: "Patch & runbook" },
] as const;
type TabValue = (typeof TABS)[number]["value"];

function MoneyStat({ label, value, tone }: { label: string; value: number; tone?: "hero" | "muted" }) {
  return (
    <div className={cn("min-w-0 rounded-xl px-4 py-3", tone === "hero" ? "accent-gradient text-white shadow-[0_14px_40px_-18px_rgb(224_122_127/0.8)]" : "bg-foreground/[0.04]")}>
      <p className={cn("text-[11px] font-medium", tone === "hero" ? "text-white/85" : "text-muted-foreground")}>{label}</p>
      <p className="num-display mt-1 truncate text-[28px] leading-none tabular-nums">{usd(value, { whole: value >= 100 })}</p>
    </div>
  );
}

function RemediateDialog({
  finding,
  open,
  onOpenChange,
}: {
  finding: FindingDetail;
  open: boolean;
  onOpenChange: (o: boolean) => void;
}) {
  const qc = useQueryClient();
  const router = useRouter();
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reason, setReason] = useState("");
  const job = useJob(jobId);
  const handled = useRef<string | null>(null);
  const needsOverride = finding.requires_override;

  useEffect(() => {
    if (!open) {
      setJobId(null);
      setReason("");
      handled.current = null;
    }
  }, [open]);

  useEffect(() => {
    const j = job.data;
    if (!j || handled.current === j.id) return;
    if (j.status === "completed") {
      handled.current = j.id;
      void qc.invalidateQueries({ queryKey: qk.finding(finding.id) });
      void qc.invalidateQueries({ queryKey: ["prs"] });
      void qc.invalidateQueries({ queryKey: qk.dashboard });
      const prId = typeof j.result?.pr_id === "string" ? j.result.pr_id : null;
      toast.success("Pull request opened", { description: "Patch validated and pushed with a rollback script." });
      if (prId) setTimeout(() => router.push(`/prs/${prId}`), 700);
    } else if (j.status === "failed") {
      handled.current = j.id;
      toast.error("Remediation failed", { description: j.error ?? undefined });
    }
  }, [job.data, qc, finding.id, router]);

  const start = async () => {
    setBusy(true);
    try {
      const body = needsOverride ? { override_safety: true, override_reason: reason.trim() } : {};
      const { job_id } = await api.findings.remediate(finding.id, body);
      setJobId(job_id);
    } catch (e) {
      toast.error("Couldn't start remediation", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  const running = !!jobId && job.data?.status !== "completed" && job.data?.status !== "failed";
  const clickops = finding.iac.mode === "clickops";

  return (
    <Dialog open={open} onOpenChange={(o) => !running && onOpenChange(o)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{clickops ? "Open runbook pull request" : "Open verified pull request"}</DialogTitle>
          <DialogDescription>
            {clickops
              ? "SnipOps commits a reviewed ops runbook and rollback script for this unmanaged resource."
              : "SnipOps applies the HCL patch, validates it in a sandbox (fmt, validate, tflint) and opens a pull request with a rollback script."}
          </DialogDescription>
        </DialogHeader>

        {!jobId ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2 text-xs">
              <div className="rounded-lg bg-foreground/[0.04] p-3">
                <p className="text-muted-foreground">Savings</p>
                <p className="mt-0.5 font-mono text-sm tabular-nums">{usd(finding.monthly_savings_usd)}/mo</p>
              </div>
              <div className="rounded-lg bg-foreground/[0.04] p-3">
                <p className="text-muted-foreground">Safety score</p>
                <div className="mt-1">
                  <SafetyPill score={finding.safety_score} withLabel />
                </div>
              </div>
            </div>
            {needsOverride && (
              <div className="space-y-2 rounded-xl border border-danger/30 bg-danger/[0.06] p-3">
                <p className="flex items-center gap-1.5 text-xs font-medium text-danger">
                  <ShieldAlert className="size-3.5" /> This finding is below the manual-PR safety threshold.
                </p>
                <Label htmlFor="override-reason" className="text-xs">
                  Override reason (recorded in the audit log)
                </Label>
                <Textarea
                  id="override-reason"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Confirmed with the owning team that this resource is safe to change."
                  className="min-h-20 text-sm"
                />
              </div>
            )}
          </div>
        ) : (
          <JobProgress job={job.data} pendingLabel="Queuing remediation…" />
        )}

        <DialogFooter>
          {!jobId ? (
            <>
              <Button variant="ghost" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button className={blackPill} onClick={start} disabled={busy || (needsOverride && reason.trim().length < 8)}>
                <GitPullRequest /> {needsOverride ? "Override and open PR" : "Open pull request"}
              </Button>
            </>
          ) : (
            <Button variant="outline" disabled={running} onClick={() => onOpenChange(false)}>
              {running ? "Working…" : "Close"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DismissDialog({ finding, open, onOpenChange }: { finding: FindingDetail; open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) setReason("");
  }, [open]);

  const submit = async () => {
    setBusy(true);
    try {
      await api.findings.dismiss(finding.id, reason.trim());
      void qc.invalidateQueries({ queryKey: qk.finding(finding.id) });
      void qc.invalidateQueries({ queryKey: ["findings"] });
      void qc.invalidateQueries({ queryKey: qk.dashboard });
      toast.success("Finding dismissed");
      onOpenChange(false);
    } catch (e) {
      toast.error("Couldn't dismiss finding", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Dismiss finding</DialogTitle>
          <DialogDescription>Dismissed findings stay hidden from quick wins and future scans keep the decision.</DialogDescription>
        </DialogHeader>
        <Label htmlFor="dismiss-reason" className="text-xs">
          Reason
        </Label>
        <Textarea
          id="dismiss-reason"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Reserved capacity for the Q1 migration."
          className="min-h-20 text-sm"
        />
        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={submit} disabled={busy || reason.trim().length < 3}>
            <Ban /> Dismiss finding
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ActionCard({ finding }: { finding: FindingDetail }) {
  const a = finding.recommended_action;
  const r = finding.rightsizing;
  return (
    <GlassPanel>
      <PanelHeader
        title="Recommended action"
        description={a.summary}
        actions={
          <div className="flex shrink-0 gap-1">
            {a.destructive && <Pill tone="bad">destructive</Pill>}
            <Pill tone={a.automatable ? "good" : "warn"}>{a.automatable ? "automatable" : "manual"}</Pill>
          </div>
        }
      />
      <div className="space-y-3 px-5 pb-4 pt-3 text-[13px] leading-relaxed">
        <p>{a.rationale}</p>
        {r && (
          <div className="rounded-xl bg-foreground/[0.04] p-3">
            <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
              <span className="rounded-md bg-background/70 px-1.5 py-0.5">{r.current_type}</span>
              <ArrowUpRight className="size-3.5 rotate-45 text-coral" />
              <span className="rounded-md bg-success/15 px-1.5 py-0.5 text-success">{r.target_type}</span>
              <span className="ml-auto text-muted-foreground">
                {usd(r.current_hourly_usd)}/h → {usd(r.target_hourly_usd)}/h · −{pct(r.savings_pct, 0)}
              </span>
            </div>
            {r.alternatives.length > 0 && (
              <ul className="mt-2 space-y-1 text-xs text-muted-foreground">
                {r.alternatives.map((alt) => (
                  <li key={alt.target_type} className="flex gap-2">
                    <span className="font-mono text-foreground">{alt.target_type}</span>
                    <span className="truncate">{alt.reason}</span>
                    <span className="ml-auto shrink-0 font-mono">{usd(alt.monthly_savings_usd, { whole: true })}/mo</span>
                  </li>
                ))}
              </ul>
            )}
            {r.notes.length > 0 && <p className="mt-2 text-xs text-muted-foreground">{r.notes.join(" ")}</p>}
          </div>
        )}
        {a.pre_actions.length > 0 && (
          <div>
            <p className="mb-1 text-xs font-medium text-muted-foreground">Before applying</p>
            <ul className="list-disc space-y-0.5 pl-4 text-xs">
              {a.pre_actions.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </div>
        )}
        {a.advisories.length > 0 && (
          <div className="rounded-lg border border-warning/30 bg-warning/[0.08] px-3 py-2 text-xs">
            {a.advisories.map((p) => (
              <p key={p}>{p}</p>
            ))}
          </div>
        )}
        {finding.dismissed_reason && (
          <p className="rounded-lg bg-foreground/5 px-3 py-2 text-xs text-muted-foreground">Dismissed: {finding.dismissed_reason}</p>
        )}
      </div>
    </GlassPanel>
  );
}

function FindingSkeleton() {
  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-4 px-4 py-6 sm:px-6">
      <Skeleton className="h-4 w-24" />
      <Skeleton className="h-10 w-80" />
      <div className="grid gap-3 sm:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <Skeleton key={i} className="h-20 rounded-xl" />
        ))}
      </div>
      <Skeleton className="h-9 w-96 rounded-lg" />
      <Skeleton className="h-80 rounded-2xl" />
    </div>
  );
}

export function FindingDetailView({ id }: { id: string }) {
  const q = useFinding(id);
  const me = useMe();
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const tabParam = sp.get("tab");
  const tab: TabValue = TABS.some((t) => t.value === tabParam) ? (tabParam as TabValue) : "telemetry";
  const [remediate, setRemediate] = useState(false);
  const [dismiss, setDismiss] = useState(false);

  const setTab = (v: string) => {
    const next = new URLSearchParams(sp.toString());
    if (v === "telemetry") next.delete("tab");
    else next.set("tab", v);
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      const i = ["1", "2", "3"].indexOf(e.key);
      if (i >= 0) setTab(TABS[i].value);
      else if (e.key === "Escape" && !document.querySelector("[role=dialog]")) router.push("/findings");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (q.isPending) return <FindingSkeleton />;
  if (q.isError)
    return (
      <div className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6">
        <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load this finding" />
      </div>
    );

  const f = q.data;
  const canAct = me.data?.user.role !== "viewer";
  // manual_pr_allowed=false means runbook only; requires_override means an admin may force a PR.
  const livePr = f.pr !== null && f.pr.pr_state !== "closed";
  const actionable =
    (f.status === "open" || f.status === "blocked_safety") && !livePr && f.manual_pr_allowed && !f.override_blocked_reason;
  const overrideNeedsAdmin = f.requires_override && me.data?.user.role !== "admin";

  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-5 px-4 py-6 sm:px-6">
      <div className="space-y-3">
        <Link href="/findings" className="inline-flex items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
          <ArrowLeft className="size-3.5" /> Findings
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 space-y-2">
            <p className="text-sm text-muted-foreground">
              {FINDING_LABEL[f.finding_type]} · {RESOURCE_LABEL[f.resource.resource_type]}
            </p>
            <h1 className="break-all font-mono text-2xl font-medium tracking-tight sm:text-3xl">{f.resource.name ?? f.resource.resource_id}</h1>
            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge status={f.status} />
              <EnvBadge env={f.resource.environment} />
              <WorkloadBadge workload={f.workload_class} />
              <IacBadge iac={f.iac} />
              <SafetyPill score={f.safety_score} withLabel />
              {f.intent_flags.map((flag) => (
                <Pill key={flag} tone="lilac" mono>
                  {flag}
                </Pill>
              ))}
            </div>
            <p className="font-mono text-[11px] text-muted-foreground">
              {f.resource.resource_id} · {f.resource.region} · acct {f.resource.account_id} · updated {relTime(f.updated_at)}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {f.pr && (
              <Button asChild className={livePr ? blackPill : "rounded-full"} variant={livePr ? undefined : "outline"}>
                <Link href={`/prs/${f.pr.id}`}>
                  <GitPullRequest /> View PR {f.pr.pr_number ? `#${f.pr.pr_number}` : ""}
                </Link>
              </Button>
            )}
            {!livePr && (
              actionable && (
                <Button
                  className={blackPill}
                  disabled={!canAct || overrideNeedsAdmin}
                  onClick={() => setRemediate(true)}
                  title={!canAct ? "Viewers can't open pull requests" : overrideNeedsAdmin ? "Only an admin can override a safety block" : undefined}
                >
                  <Sparkles /> {f.requires_override ? "Review override" : "Open verified PR"}
                </Button>
              )
            )}
            {f.status === "open" && !livePr && (
              <Button variant="outline" className="rounded-full" disabled={!canAct} onClick={() => setDismiss(true)}>
                <Ban /> Dismiss
              </Button>
            )}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MoneyStat label="Current / mo" value={f.current_monthly_usd} />
        <MoneyStat label="Projected / mo" value={f.projected_monthly_usd} />
        <MoneyStat label="Savings / mo" value={f.monthly_savings_usd} tone="hero" />
        <MoneyStat label="Savings / yr" value={f.annual_savings_usd} />
      </div>

      {f.finding_type === "zombie_ec2" && <ScreamCard finding={f} canAct={canAct} />}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
        <ActionCard finding={f} />
        {f.pr ? (
          <GlassPanel>
            <PanelHeader title="Pull request" description={f.pr.repo_full_name} actions={<PrStateBadge state={f.pr.pr_state} />} />
            <div className="space-y-2 px-5 pb-4 pt-3 text-xs">
              <p className="text-[13px] font-medium leading-snug">{f.pr.title}</p>
              <p className="font-mono text-muted-foreground">{f.pr.branch_name}</p>
              <Pill tone={f.pr.validation_passed ? "good" : "bad"}>{f.pr.validation_passed ? "validation passed" : "validation failed"}</Pill>
              <Button asChild variant="outline" size="sm" className="mt-2 w-full rounded-full">
                <Link href={`/prs/${f.pr.id}`}>Open PR details</Link>
              </Button>
            </div>
          </GlassPanel>
        ) : (
          <GlassPanel>
            <PanelHeader title="PR eligibility" description="Gated by the deterministic safety score and org policy" />
            <ul className="space-y-2 px-5 pb-4 pt-3 text-xs">
              <li className="flex items-center justify-between">
                <span>Auto-PR eligible</span>
                <Pill tone={f.auto_pr_eligible ? "good" : "neutral"}>{f.auto_pr_eligible ? "yes" : "no"}</Pill>
              </li>
              <li className="flex items-center justify-between">
                <span>Manual PR allowed</span>
                <Pill tone={f.manual_pr_allowed && !f.requires_override ? "good" : "bad"}>
                  {!f.manual_pr_allowed
                    ? "no, runbook only"
                    : f.override_blocked_reason
                      ? "no, breaks Terraform"
                      : f.requires_override
                        ? "admin override"
                        : "yes"}
                </Pill>
              </li>
              {f.override_blocked_reason && !f.pr && (
                <li className="rounded-lg bg-danger/[0.07] p-2.5 leading-relaxed text-danger">
                  {f.override_blocked_reason} Update or remove those references first.
                </li>
              )}
              <li className="flex items-center justify-between">
                <span>Mapping</span>
                <span className="truncate font-mono text-muted-foreground">{f.iac.file_path ? `${f.iac.file_path}${f.iac.line_start ? `:${f.iac.line_start}` : ""}` : "no IaC file"}</span>
              </li>
            </ul>
          </GlassPanel>
        )}
      </div>

      <Tabs value={tab} onValueChange={setTab} className="gap-4">
        <div className="scroll-thin -mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
          <TabsList className="h-9 rounded-full bg-foreground/[0.05] p-1">
            {TABS.map((t, i) => (
              <TabsTrigger key={t.value} value={t.value} className="rounded-full px-3.5 text-xs">
                {t.label}
                <kbd className="ml-1.5 hidden font-mono text-[10px] text-muted-foreground/70 md:inline">{i + 1}</kbd>
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <TabsContent value="telemetry">
          <TelemetryTab finding={f} />
        </TabsContent>
        <TabsContent value="blast">
          <BlastTab finding={f} />
        </TabsContent>
        <TabsContent value="patch">
          <PatchTab finding={f} />
        </TabsContent>
      </Tabs>

      <RemediateDialog finding={f} open={remediate} onOpenChange={setRemediate} />
      <DismissDialog finding={f} open={dismiss} onOpenChange={setDismiss} />
    </div>
  );
}
