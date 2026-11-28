"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import NumberFlow from "@number-flow/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import ReactMarkdown from "react-markdown";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { toast } from "sonner";
import {
  ArrowLeft,
  CheckCircle2,
  CircleDashed,
  Download,
  ExternalLink,
  FileCode2,
  GitBranch,
  GitMerge,
  Loader2,
  XCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  CodeBlock,
  EmptyState,
  ErrorState,
  GlassPanel,
  HclDiff,
  PanelHeader,
  Pill,
  PrStateBadge,
  blackPill,
  errorMessage,
} from "@/components/app/primitives";
import { LedgerTable, METHOD_LABEL } from "@/components/app/ledger/ledger-table";
import { api } from "@/lib/api/client";
import type { LedgerEntry, PullRequestDetail, ValidationStep } from "@/lib/api/types";
import { FINDING_LABEL, dateTime, relTime, usd } from "@/lib/format";
import { qk, useMe, usePr } from "@/lib/queries";
import { cn } from "@/lib/utils";

const STEP_LABEL: Record<ValidationStep["name"], string> = {
  terraform_fmt: "terraform fmt -check",
  terraform_init: "terraform init -backend=false",
  terraform_validate: "terraform validate",
  tflint: "tflint",
  hcl_syntax: "HCL syntax parse",
  hcl_references: "Reference integrity",
};

const isOpen = (s: PullRequestDetail["pr_state"]) => s === "open" || s === "simulated_open";

function Markdown({ source }: { source: string }) {
  return (
    <div
      className={cn(
        "max-w-none text-[14px] leading-relaxed",
        "[&_h1]:mb-3 [&_h1]:mt-6 [&_h1]:font-display [&_h1]:text-3xl [&_h1:first-child]:mt-0",
        "[&_h2]:mb-2 [&_h2]:mt-6 [&_h2]:text-base [&_h2]:font-semibold [&_h2:first-child]:mt-0",
        "[&_h3]:mb-2 [&_h3]:mt-5 [&_h3]:text-sm [&_h3]:font-semibold",
        "[&_p]:my-2.5 [&_ul]:my-2.5 [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:my-2.5 [&_ol]:list-decimal [&_ol]:pl-5 [&_li]:my-1",
        "[&_a]:text-coral [&_a]:underline [&_a]:underline-offset-2",
        "[&_code]:rounded [&_code]:bg-foreground/[0.06] [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-[12px]",
        "[&_pre]:scroll-thin [&_pre]:my-3 [&_pre]:overflow-x-auto [&_pre]:rounded-xl [&_pre]:border [&_pre]:bg-card/70 [&_pre]:p-3 [&_pre_code]:bg-transparent [&_pre_code]:p-0",
        "[&_blockquote]:my-3 [&_blockquote]:border-l-2 [&_blockquote]:border-coral [&_blockquote]:pl-3 [&_blockquote]:text-muted-foreground",
        "[&_table]:my-3 [&_table]:w-full [&_table]:text-[13px] [&_th]:border-b [&_th]:px-2 [&_th]:py-1.5 [&_th]:text-left [&_th]:font-medium [&_td]:border-b [&_td]:px-2 [&_td]:py-1.5",
        "[&_hr]:my-5 [&_details]:my-3 [&_summary]:cursor-pointer [&_summary]:font-medium",
      )}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize]}
        components={{
          input: ({ checked }) => (
            <input type="checkbox" checked={!!checked} disabled readOnly aria-label={checked ? "Check passed" : "Check not passed"} />
          ),
          pre: ({ children }) => <pre tabIndex={0}>{children}</pre>,
        }}
      >
        {source}
      </ReactMarkdown>
    </div>
  );
}

function StepRow({ step }: { step: ValidationStep }) {
  const [open, setOpen] = useState(step.status === "failed");
  const Icon = step.status === "passed" ? CheckCircle2 : step.status === "failed" ? XCircle : CircleDashed;
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="border-b last:border-0">
      <CollapsibleTrigger className="flex w-full items-center gap-3 px-5 py-2.5 text-left outline-none transition-colors hover:bg-foreground/[0.03] focus-visible:bg-foreground/[0.05]">
        <Icon
          className={cn(
            "size-4 shrink-0",
            step.status === "passed" && "text-success",
            step.status === "failed" && "text-danger",
            step.status === "skipped" && "text-muted-foreground",
          )}
        />
        <span className="flex-1 font-mono text-[13px]">{STEP_LABEL[step.name] ?? step.name}</span>
        <Pill tone="neutral">{step.runner}</Pill>
        <span className="w-16 text-right font-mono text-xs tabular-nums text-muted-foreground">{(step.duration_ms / 1000).toFixed(2)}s</span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="px-5 pb-3">
          {step.output.trim() ? (
            <CodeBlock code={step.output} lang="text" copyable={false} maxHeight={240} />
          ) : (
            <p className="text-xs text-muted-foreground">No output.</p>
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

function ValidationPanel({ pr }: { pr: PullRequestDetail }) {
  const v = pr.validation;
  return (
    <div className="space-y-4">
      <GlassPanel className="overflow-hidden">
        <PanelHeader
          title="Sandbox validation"
          description={v ? `Runner · ${v.runner}. Network-isolated, no provider credentials.` : "No validation report was recorded"}
          actions={<Pill tone={pr.validation_passed ? "good" : "bad"}>{pr.validation_passed ? "all checks passed" : "checks failed"}</Pill>}
        />
        <div className="mt-3 border-t">
          {v && v.steps.length > 0 ? (
            v.steps.map((s) => <StepRow key={s.name} step={s} />)
          ) : (
            <EmptyState title="No validation steps" description="This pull request was created without a sandbox run." className="py-8" />
          )}
        </div>
      </GlassPanel>
      {pr.validation_logs && (
        <GlassPanel>
          <PanelHeader title="Full validation log" />
          <div className="p-5 pt-3">
            <CodeBlock code={pr.validation_logs} lang="text" filename={`validation_${pr.resource_id}.log`} maxHeight={420} />
          </div>
        </GlassPanel>
      )}
    </div>
  );
}

const CONFETTI = ["var(--coral)", "var(--peach)", "var(--gold)", "var(--lilac)", "var(--rose)", "var(--success)"];

function Celebration({ entries, onClose }: { entries: LedgerEntry[]; onClose: () => void }) {
  const reduce = useReducedMotion();
  const main = entries.find((e) => e.verification_window === "T+30d") ?? entries[0];
  const [shown, setShown] = useState(0);
  const pieces = useMemo(
    () =>
      Array.from({ length: 44 }, (_, i) => {
        const angle = (i / 44) * Math.PI * 2 + (i % 3) * 0.2;
        const dist = 160 + ((i * 37) % 140);
        return {
          x: Math.cos(angle) * dist,
          y: Math.sin(angle) * dist - 40,
          r: ((i * 53) % 360) - 180,
          c: CONFETTI[i % CONFETTI.length],
          w: 6 + (i % 4) * 2,
          round: i % 3 === 0,
        };
      }),
    [],
  );

  return (
    <motion.div
      role="dialog"
      aria-modal="true"
      aria-labelledby="celebrate-title"
      className="fixed inset-0 z-50 grid place-items-center bg-[#15110f]/45 p-4 backdrop-blur-sm"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      onClick={onClose}
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <motion.div
        onClick={(e) => e.stopPropagation()}
        initial={reduce ? false : { scale: 0.9, y: 16, opacity: 0 }}
        animate={{ scale: 1, y: 0, opacity: 1 }}
        transition={{ type: "spring", stiffness: 260, damping: 22 }}
        onAnimationComplete={() => setShown(main?.verified_monthly_usd ?? 0)}
        className="glass glass-strong relative w-full max-w-md overflow-visible rounded-3xl p-7 text-center"
      >
        {!reduce && (
          <div aria-hidden className="pointer-events-none absolute left-1/2 top-16">
            {pieces.map((p, i) => (
              <motion.span
                key={i}
                className={cn("absolute block", p.round ? "rounded-full" : "rounded-[2px]")}
                style={{ background: p.c, width: p.w, height: p.round ? p.w : p.w * 0.45 }}
                initial={{ x: 0, y: 0, opacity: 1, rotate: 0, scale: 0.4 }}
                animate={{ x: p.x, y: [0, p.y, p.y + 220], opacity: [1, 1, 0], rotate: p.r * 3, scale: 1 }}
                transition={{ duration: 1.8, ease: [0.15, 0.7, 0.4, 1], delay: 0.08 + (i % 6) * 0.02 }}
              />
            ))}
          </div>
        )}
        <div className="accent-gradient mx-auto grid size-14 place-items-center rounded-full text-white shadow-[0_12px_30px_-10px_rgb(224_122_127/0.9)]">
          <GitMerge className="size-6" />
        </div>
        <h2 id="celebrate-title" className="mt-4 font-display text-3xl leading-tight">
          Merged and verified
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">Billing data reconciled against the prediction.</p>
        <div className="mt-5" aria-live="polite">
          <NumberFlow
            value={shown}
            locales="en-US"
            format={{ style: "currency", currency: "USD", maximumFractionDigits: 2 }}
            className="num-display text-6xl leading-none text-coral"
          />
          <p className="mt-1 text-xs text-muted-foreground">verified savings per month</p>
        </div>
        <ul className="mt-5 space-y-1.5 text-left">
          {entries.map((e, i) => (
            <motion.li
              key={e.id}
              initial={reduce ? false : { opacity: 0, x: -8 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: 0.5 + i * 0.12 }}
              className="flex items-center gap-2 rounded-lg bg-foreground/[0.04] px-3 py-2 text-xs"
            >
              <CheckCircle2 className="size-3.5 text-success" />
              <span className="font-mono">{e.verification_window}</span>
              <span className="text-muted-foreground">{METHOD_LABEL[e.method]}</span>
              <span className="ml-auto font-mono tabular-nums">{usd(e.verified_monthly_usd)}</span>
            </motion.li>
          ))}
        </ul>
        <div className="mt-6 flex justify-center gap-2">
          <Button variant="outline" className="rounded-full" onClick={onClose} autoFocus>
            Close
          </Button>
          <Button asChild className={blackPill}>
            <Link href="/ledger">Open savings ledger</Link>
          </Button>
        </div>
      </motion.div>
    </motion.div>
  );
}

function PrSkeleton() {
  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-4 px-4 py-6 sm:px-6">
      <Skeleton className="h-4 w-28" />
      <Skeleton className="h-9 w-[min(36rem,100%)]" />
      <Skeleton className="h-5 w-72" />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <Skeleton className="h-96 rounded-2xl" />
        <Skeleton className="h-72 rounded-2xl" />
      </div>
    </div>
  );
}

export function PrDetailView({ id }: { id: string }) {
  const q = usePr(id);
  const me = useMe();
  const qc = useQueryClient();
  const [merging, setMerging] = useState(false);
  const [celebrate, setCelebrate] = useState<LedgerEntry[] | null>(null);

  if (q.isPending) return <PrSkeleton />;
  if (q.isError)
    return (
      <div className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6">
        <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load this pull request" />
      </div>
    );

  const pr = q.data;
  const demo = !!me.data?.org.is_demo_mode;
  const canMerge = demo && isOpen(pr.pr_state) && me.data?.user.role !== "viewer";

  const simulate = async () => {
    setMerging(true);
    try {
      const res = await api.prs.simulateMerge(pr.id);
      qc.setQueryData<PullRequestDetail>(qk.pr(pr.id), (old) => (old ? { ...old, ...res.pr, ledger: res.ledger } : old));
      void qc.invalidateQueries({ queryKey: qk.pr(pr.id) });
      void qc.invalidateQueries({ queryKey: ["prs"] });
      void qc.invalidateQueries({ queryKey: ["ledger"] });
      void qc.invalidateQueries({ queryKey: qk.dashboard });
      void qc.invalidateQueries({ queryKey: qk.finding(pr.finding_id) });
      setCelebrate(res.ledger);
    } catch (e) {
      toast.error("Couldn't simulate the merge", { description: errorMessage(e) });
    } finally {
      setMerging(false);
    }
  };

  const verified = pr.ledger.find((e) => e.verification_window === "T+30d") ?? pr.ledger[0];

  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-5 px-4 py-6 sm:px-6">
      <div className="space-y-3">
        <Link href="/prs" className="inline-flex items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground">
          <ArrowLeft className="size-3.5" /> Pull requests
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 max-w-3xl space-y-2">
            <h1 className="font-display text-3xl leading-tight tracking-tight sm:text-4xl">{pr.title}</h1>
            <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              <PrStateBadge state={pr.pr_state} />
              <Pill tone={pr.validation_passed ? "good" : "bad"}>{pr.validation_passed ? "validated" : "validation failed"}</Pill>
              <span className="font-mono">
                {pr.repo_full_name}
                {pr.pr_number ? ` #${pr.pr_number}` : ""}
              </span>
              <span aria-hidden>·</span>
              <span className="inline-flex items-center gap-1 font-mono">
                <GitBranch className="size-3" /> {pr.branch_name}
              </span>
              <span aria-hidden>·</span>
              <span>
                opened {relTime(pr.created_at)} by {pr.created_by_email ?? "SnipOps"}
              </span>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            {canMerge && (
              <Button className={cn(blackPill, "relative overflow-hidden")} onClick={simulate} disabled={merging}>
                {merging ? <Loader2 className="animate-spin" /> : <GitMerge />}
                {merging ? "Merging and verifying…" : "Simulate merge & verify savings"}
              </Button>
            )}
            <Button asChild variant="outline" className="rounded-full">
              <a href={api.prs.rollbackUrl(pr.id)} download={`rollback_${pr.resource_id}.sh`}>
                <Download /> rollback.sh
              </a>
            </Button>
            {pr.pr_url && (
              <Button asChild variant="outline" className="rounded-full">
                <a href={pr.pr_url} target="_blank" rel="noreferrer">
                  <ExternalLink /> GitHub
                </a>
              </Button>
            )}
          </div>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <Tabs defaultValue="description" className="min-w-0 gap-4">
          <div className="scroll-thin -mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
            <TabsList className="rounded-full bg-foreground/[0.05] p-1">
              <TabsTrigger value="description" className="rounded-full px-3.5 text-xs">
                Description
              </TabsTrigger>
              <TabsTrigger value="changes" className="rounded-full px-3.5 text-xs">
                Changes <span className="font-mono text-[10px] text-muted-foreground">{pr.files_changed.length}</span>
              </TabsTrigger>
              <TabsTrigger value="validation" className="rounded-full px-3.5 text-xs">
                Validation
              </TabsTrigger>
              <TabsTrigger value="rollback" className="rounded-full px-3.5 text-xs">
                Rollback
              </TabsTrigger>
            </TabsList>
          </div>
          <TabsContent value="description">
            <GlassPanel className="p-5 sm:p-7">
              {pr.body_markdown.trim() ? <Markdown source={pr.body_markdown} /> : <EmptyState title="No description" className="py-8" />}
            </GlassPanel>
          </TabsContent>
          <TabsContent value="changes">
            <GlassPanel className="overflow-hidden">
              <PanelHeader title="HCL diff" description={pr.commit_sha ? `Commit ${pr.commit_sha.slice(0, 12)}` : "Uncommitted patch"} />
              <div className="mt-3 border-t pb-3">
                {pr.hcl_diff.trim() ? (
                  <HclDiff diff={pr.hcl_diff} />
                ) : (
                  <EmptyState title="No HCL changes" description="Runbook pull requests add scripts instead of editing Terraform." className="py-8" />
                )}
              </div>
            </GlassPanel>
          </TabsContent>
          <TabsContent value="validation">
            <ValidationPanel pr={pr} />
          </TabsContent>
          <TabsContent value="rollback">
            <GlassPanel>
              <PanelHeader title="Rollback script" description="Restores the previous configuration if anything regresses after merge." />
              <div className="p-5 pt-3">
                <CodeBlock code={pr.rollback_script} lang="bash" filename={`rollback_${pr.resource_id}.sh`} maxHeight={520} />
              </div>
            </GlassPanel>
          </TabsContent>
        </Tabs>

        <aside className="space-y-4 lg:pt-[52px]">
          <GlassPanel className="p-5">
            <p className="text-xs text-muted-foreground">{verified ? "Verified savings / mo" : "Predicted savings / mo"}</p>
            <p className="num-display mt-1 text-[44px] leading-none tabular-nums">{usd(verified?.verified_monthly_usd ?? pr.monthly_savings_usd, { whole: true })}</p>
            {verified && (
              <p className="mt-2 text-xs text-muted-foreground">
                predicted {usd(verified.predicted_monthly_usd)} · {METHOD_LABEL[verified.method]}
              </p>
            )}
            <dl className="mt-4 space-y-1.5 border-t pt-3 text-xs">
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">Resource</dt>
                <dd className="truncate font-mono">{pr.resource_name ?? pr.resource_id}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">Finding</dt>
                <dd>
                  <Link href={`/findings/${pr.finding_id}`} className="hover:text-coral">
                    {FINDING_LABEL[pr.finding_type]}
                  </Link>
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted-foreground">Merged</dt>
                <dd>{pr.merged_at ? dateTime(pr.merged_at) : "not yet"}</dd>
              </div>
            </dl>
          </GlassPanel>
          <GlassPanel>
            <PanelHeader title="Files changed" />
            <ul className="space-y-1 px-5 pb-4 pt-2">
              {pr.files_changed.length === 0 && <li className="text-xs text-muted-foreground">No files recorded.</li>}
              {pr.files_changed.map((f) => (
                <li key={f} className="flex items-center gap-2 font-mono text-[12px]">
                  <FileCode2 className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate" title={f}>
                    {f}
                  </span>
                </li>
              ))}
            </ul>
          </GlassPanel>
        </aside>
      </div>

      <GlassPanel className="overflow-hidden">
        <PanelHeader title="Ledger entries" description="Cost Explorer reconciliation at T+7, T+30 and T+90 days after merge" />
        <div className="mt-3 border-t">
          <LedgerTable
            entries={pr.ledger}
            showPr={false}
            empty={
              <EmptyState
                title={isOpen(pr.pr_state) ? "Waiting for merge" : "No verification yet"}
                description={
                  isOpen(pr.pr_state)
                    ? demo
                      ? "Simulate the merge to run the cost verifier on this sandbox."
                      : "Once merged, the cost verifier reconciles billing data at T+7d, T+30d and T+90d."
                    : "The cost verifier hasn't produced an entry for this pull request."
                }
              />
            }
          />
        </div>
      </GlassPanel>

      <AnimatePresence>{celebrate && <Celebration entries={celebrate} onClose={() => setCelebrate(null)} />}</AnimatePresence>
    </div>
  );
}
