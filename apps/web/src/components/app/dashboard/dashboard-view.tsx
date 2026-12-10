"use client";

import Link from "next/link";
import { ArrowUpRight, Radar, ShieldCheck, TrendingDown } from "lucide-react";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  EmptyState,
  EnvBadge,
  ErrorState,
  GlassPanel,
  IacBadge,
  KpiCard,
  PanelHeader,
  SafetyPill,
  StatusBadge,
  blackPill,
  stepDetailChips,
} from "@/components/app/primitives";
import { useScan } from "@/components/app/scan/scan-provider";
import type { DashboardSummary, Environment, FindingStatus } from "@/lib/api/types";
import { FINDING_LABEL, STATUS_LABEL, pct, relTime, usd } from "@/lib/format";
import { useDashboard } from "@/lib/queries";

const ENV_FILL: Record<Environment, string> = {
  prod: "var(--coral)",
  staging: "var(--chart-2)",
  dev: "var(--chart-3)",
  unknown: "var(--muted-foreground)",
};

const STATUS_FILL: Record<FindingStatus, string> = {
  open: "var(--gold)",
  pr_created: "var(--lilac)",
  merged: "var(--success)",
  dismissed: "var(--muted-foreground)",
  blocked_safety: "var(--danger)",
  ignored_by_policy: "var(--rose)",
};

function ChartTip({ active, payload, label }: { active?: boolean; payload?: { value: number; payload: { count: number } }[]; label?: string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="glass glass-strong rounded-lg px-3 py-2 text-xs shadow-lg">
      <p className="font-medium">{label}</p>
      <p className="font-mono tabular-nums">{usd(payload[0].value, { whole: true })}/mo</p>
      <p className="text-muted-foreground">{payload[0].payload.count} findings</p>
    </div>
  );
}

function BreakdownChart({ data, fills, id }: { data: { name: string; value: number; count: number }[]; fills: string[]; id: string }) {
  if (data.every((d) => d.value === 0)) return <EmptyState title="Nothing to chart yet" description="Savings appear here after the first scan." className="py-10" />;
  return (
    <div className="h-64 px-2 pb-3" role="img" aria-label={`Monthly savings by ${id}`}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} layout="vertical" margin={{ top: 4, right: 56, bottom: 4, left: 4 }} barCategoryGap={10}>
          <XAxis type="number" hide />
          <YAxis
            type="category"
            dataKey="name"
            width={74}
            axisLine={false}
            tickLine={false}
            tick={{ fill: "var(--muted-foreground)", fontSize: 12 }}
          />
          <Tooltip content={<ChartTip />} cursor={{ fill: "var(--foreground)", opacity: 0.04 }} />
          <Bar dataKey="value" radius={[4, 8, 8, 4]} isAnimationActive>
            {data.map((d, i) => (
              <Cell key={d.name} fill={fills[i]} />
            ))}
            <LabelList
              dataKey="value"
              position="right"
              formatter={(v: unknown) => usd(Number(v), { compact: true })}
              style={{ fill: "var(--foreground)", fontSize: 12, fontFamily: "var(--font-geist-mono)" }}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function StatusSummary({ data }: { data: DashboardSummary }) {
  const entries = (Object.keys(STATUS_LABEL) as FindingStatus[]).map((s) => ({ s, n: data.findings_by_status[s] ?? 0 }));
  const total = entries.reduce((a, b) => a + b.n, 0);
  return (
    <GlassPanel>
      <PanelHeader title="Findings by status" description={`${total} total across ${data.resources_count} resources`} />
      <div className="px-5 pb-4 pt-3">
        <div className="flex h-2 overflow-hidden rounded-full bg-foreground/8">
          {entries.map(({ s, n }) => (n > 0 && total > 0 ? <div key={s} style={{ width: `${(n / total) * 100}%`, background: STATUS_FILL[s] }} /> : null))}
        </div>
        <ul className="mt-3 divide-y">
          {entries.map(({ s, n }) => (
            <li key={s}>
              <Link href={`/findings?status=${s}`} className="flex items-center justify-between py-1.5 text-sm hover:text-coral">
                <StatusBadge status={s} />
                <span className="font-mono text-xs tabular-nums text-muted-foreground">{n}</span>
              </Link>
            </li>
          ))}
        </ul>
      </div>
    </GlassPanel>
  );
}

function LastScan({ data }: { data: DashboardSummary }) {
  const { startScan, isRunning, starting, openOverlay } = useScan();
  const scan = data.last_scan;
  const chips = scan?.result ? stepDetailChips(scan.result) : [];
  return (
    <GlassPanel>
      <PanelHeader
        title="Last scan"
        description={scan ? `${scan.status === "completed" ? "Completed" : scan.status} ${relTime(scan.finished_at ?? scan.created_at)}` : "No scan has run yet"}
        actions={
          <Button variant="outline" size="sm" disabled={starting} onClick={() => (isRunning ? openOverlay() : void startScan())}>
            <Radar /> {isRunning ? "View" : "Rescan"}
          </Button>
        }
      />
      <div className="px-5 pb-4 pt-3">
        {chips.length > 0 ? (
          <div className="flex flex-wrap gap-1.5">
            {chips.slice(0, 6).map((c) => (
              <span key={c.k} className="rounded-md bg-foreground/5 px-2 py-1 font-mono text-[11px]">
                <span className="mr-1 text-muted-foreground">{c.k}</span>
                {c.v}
              </span>
            ))}
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">Scans read your inventory, run the ML classifier, map to IaC and compute blast radius.</p>
        )}
      </div>
    </GlassPanel>
  );
}

function FirstScanButton({ label = "Run first scan" }: { label?: string }) {
  const { startScan, isRunning, starting, openOverlay } = useScan();
  return (
    <Button size="sm" className={blackPill} disabled={starting} onClick={() => (isRunning ? openOverlay() : void startScan())}>
      <Radar /> {isRunning ? "View running scan" : label}
    </Button>
  );
}

function QuickWins({ data }: { data: DashboardSummary }) {
  return (
    <GlassPanel className="overflow-hidden">
      <PanelHeader
        title="Highest-Confidence Quick Wins"
        description="Ranked by savings × safety. Everything here clears the safety gate for a verified PR."
        actions={
          <Button variant="ghost" size="sm" asChild>
            <Link href="/findings">All findings <ArrowUpRight /></Link>
          </Button>
        }
      />
      {data.quick_wins.length === 0 ? (
        <EmptyState title="No quick wins right now" description="Run a scan, or relax the minimum-savings policy in Settings." icon={<ShieldCheck className="size-5" />} />
      ) : (
        <div className="scroll-thin mt-3 overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead>
              <tr className="border-y text-left text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                <th className="px-5 py-2">Resource</th>
                <th className="px-2 py-2">Env</th>
                <th className="px-2 py-2">IaC</th>
                <th className="px-2 py-2 text-right">Savings / mo</th>
                <th className="px-2 py-2">Safety</th>
                <th className="px-5 py-2 text-right"> </th>
              </tr>
            </thead>
            <tbody>
              {data.quick_wins.map((f) => (
                <tr key={f.id} className="group border-b last:border-0 hover:bg-foreground/[0.03]">
                  <td className="px-5 py-2.5">
                    <Link href={`/findings/${f.id}`} className="block">
                      <span className="font-mono text-[13px] font-medium">{f.resource.name ?? f.resource.resource_id}</span>
                      <span className="block text-xs text-muted-foreground">{FINDING_LABEL[f.finding_type]}</span>
                    </Link>
                  </td>
                  <td className="px-2"><EnvBadge env={f.resource.environment} /></td>
                  <td className="px-2"><IacBadge iac={f.iac} /></td>
                  <td className="px-2 text-right font-mono tabular-nums">{usd(f.monthly_savings_usd, { whole: true })}</td>
                  <td className="px-2"><SafetyPill score={f.safety_score} /></td>
                  <td className="px-5 text-right">
                    <Button asChild size="sm" className={blackPill}>
                      <Link href={`/findings/${f.id}`}>Inspect &amp; Open PR</Link>
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </GlassPanel>
  );
}

export function DashboardView() {
  const q = useDashboard();
  const d = q.data;

  if (q.isError)
    return (
      <div className="mx-auto w-full max-w-[1320px] px-4 py-6 sm:px-6">
        <GlassPanel>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load the dashboard" />
        </GlassPanel>
      </div>
    );

  const wastePct = d && d.monthly_cloud_spend_usd > 0 ? (d.identified_waste_monthly_usd / d.monthly_cloud_spend_usd) * 100 : null;
  const category = (d?.by_category ?? []).slice().sort((a, b) => b.monthly_savings_usd - a.monthly_savings_usd);
  const env = (d?.by_environment ?? []).slice().sort((a, b) => b.monthly_savings_usd - a.monthly_savings_usd);
  const catFills = ["var(--coral)", "var(--chart-4)", "var(--chart-2)", "var(--chart-3)", "var(--rose)", "var(--chart-5)"];

  return (
    <div className="mx-auto w-full max-w-[1320px] space-y-5 px-4 py-6 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-muted-foreground">Executive overview</p>
          <h1 className="font-display text-4xl leading-tight tracking-tight sm:text-5xl">
            Cloud spend, <em className="text-coral">snipped.</em>
          </h1>
        </div>
        {d ? (
          <p className="text-xs text-muted-foreground">
            {d.resources_count} resources · {d.findings_count} findings · {d.last_scan ? `last scan ${relTime(d.last_scan.finished_at ?? d.last_scan.created_at)}` : "no scan yet"}
          </p>
        ) : (
          <Skeleton className="h-4 w-64" />
        )}
      </div>

      <section aria-label="Key metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard label="Monthly Cloud Spend" value={d?.monthly_cloud_spend_usd} suffix="/mo" loading={q.isPending} hint={d ? `${usd(d.tracked_monthly_spend_usd, { whole: true })} tracked across ${d.resources_count} resources` : undefined} />
        <KpiCard hero label="Identified Waste / mo" value={d?.identified_waste_monthly_usd} suffix="/mo" loading={q.isPending} icon={<TrendingDown className="size-4" />} hint={wastePct !== null ? `${pct(wastePct)} of monthly spend is recoverable` : undefined} />
        <KpiCard label="Pending PR Savings / mo" value={d?.pending_pr_savings_monthly_usd} suffix="/mo" loading={q.isPending} hint={d ? `${d.findings_by_status.pr_created ?? 0} open pull requests` : undefined} />
        <KpiCard label="Verified Realized Savings" value={d?.realized_verified_savings_annualized_usd} suffix="/yr" loading={q.isPending} hint={d ? `${usd(d.realized_verified_savings_monthly_usd, { whole: true })}/mo reconciled against Cost Explorer` : undefined} />
      </section>

      {d && d.findings_count === 0 ? (
        <GlassPanel>
          {d.last_scan ? (
            <EmptyState
              title="No waste found"
              description={`The last scan checked ${d.resources_count} resources and none met a waste rule. Idle resources need time first: 7 days for an Elastic IP, 14 for a volume, 180 for a snapshot.`}
              action={<FirstScanButton label="Scan again" />}
            />
          ) : (
            <EmptyState
              title="No findings yet"
              description="Run your first scan to see idle and over-provisioned resources, with the telemetry to prove it."
              action={<FirstScanButton />}
            />
          )}
        </GlassPanel>
      ) : (
        <>
          <section className="grid gap-4 lg:grid-cols-3">
            <GlassPanel className="lg:col-span-2">
              <PanelHeader title="Savings by category" description="Monthly recoverable spend per resource family" />
              {q.isPending ? <Skeleton className="m-5 h-52" /> : <BreakdownChart id="category" data={category.map((c) => ({ name: c.category, value: c.monthly_savings_usd, count: c.count }))} fills={catFills} />}
            </GlassPanel>
            <GlassPanel>
              <PanelHeader title="Savings by environment" description="Where the waste lives" />
              {q.isPending ? <Skeleton className="m-5 h-52" /> : <BreakdownChart id="environment" data={env.map((c) => ({ name: c.environment, value: c.monthly_savings_usd, count: c.count }))} fills={env.map((e) => ENV_FILL[e.environment])} />}
            </GlassPanel>
          </section>

          <section className="grid gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2">
              {q.isPending ? <Skeleton className="h-72 rounded-2xl" /> : d && <QuickWins data={d} />}
            </div>
            <div className="space-y-4">
              {q.isPending ? (
                <>
                  <Skeleton className="h-64 rounded-2xl" />
                  <Skeleton className="h-28 rounded-2xl" />
                </>
              ) : (
                d && (
                  <>
                    <StatusSummary data={d} />
                    <LastScan data={d} />
                  </>
                )
              )}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
