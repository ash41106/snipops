"use client";

import { useState } from "react";
import Link from "next/link";
import NumberFlow from "@number-flow/react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { BadgeDollarSign, FileJson, FileSpreadsheet } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, GlassPanel, PageHeader, PanelHeader, Pager } from "@/components/app/primitives";
import { api } from "@/lib/api/client";
import type { LedgerEntry, LedgerSummary } from "@/lib/api/types";
import { pct, shortDate, usd } from "@/lib/format";
import { useLedgerEntries, useLedgerSummary } from "@/lib/queries";
import { LedgerTable } from "./ledger-table";

const PAGE = 25;

function TrendTip({ active, payload, label }: { active?: boolean; payload?: { dataKey: string; value: number }[]; label?: string }) {
  if (!active || !payload?.length || !label) return null;
  const get = (k: string) => payload.find((p) => p.dataKey === k)?.value ?? 0;
  return (
    <div className="glass glass-strong rounded-lg px-3 py-2 text-xs shadow-lg">
      <p className="font-medium">{shortDate(label)}</p>
      <p className="mt-1 flex items-center gap-2">
        <span className="size-2 rounded-full bg-coral" /> Verified <span className="ml-auto pl-4 font-mono tabular-nums">{usd(get("realized_verified_monthly_usd"), { whole: true })}/mo</span>
      </p>
      <p className="flex items-center gap-2">
        <span className="size-2 rounded-full bg-lilac" /> Pending PRs <span className="ml-auto pl-4 font-mono tabular-nums">{usd(get("pending_pr_monthly_usd"), { whole: true })}/mo</span>
      </p>
    </div>
  );
}

function Trend({ data }: { data: LedgerSummary["trend"] }) {
  if (data.length < 2)
    return <EmptyState title="Not enough history yet" description="The trend fills in as merged pull requests pass their verification windows." className="py-12" />;
  return (
    <div className="h-64 px-1 pb-3 pt-2" role="img" aria-label="Verified and pending monthly savings over time">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 10, right: 20, bottom: 0, left: 4 }}>
          <defs>
            <linearGradient id="lg-verified" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--coral)" stopOpacity={0.45} />
              <stop offset="100%" stopColor="var(--coral)" stopOpacity={0.02} />
            </linearGradient>
            <linearGradient id="lg-pending" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--lilac)" stopOpacity={0.35} />
              <stop offset="100%" stopColor="var(--lilac)" stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis dataKey="date" tickFormatter={shortDate} tickLine={false} axisLine={false} tick={{ fill: "var(--muted-foreground)", fontSize: 11 }} minTickGap={32} />
          <YAxis
            tickFormatter={(v: number) => usd(v, { compact: true })}
            tickLine={false}
            axisLine={false}
            width={56}
            tick={{ fill: "var(--muted-foreground)", fontSize: 11, fontFamily: "var(--font-geist-mono)" }}
          />
          <Tooltip content={<TrendTip />} cursor={{ stroke: "var(--foreground)", strokeOpacity: 0.15 }} />
          <Area type="monotone" dataKey="pending_pr_monthly_usd" stroke="var(--lilac)" strokeWidth={1.5} strokeDasharray="4 3" fill="url(#lg-pending)" />
          <Area type="monotone" dataKey="realized_verified_monthly_usd" stroke="var(--coral)" strokeWidth={2} fill="url(#lg-verified)" />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

function Hero({ s }: { s: LedgerSummary | undefined }) {
  const capture = s && s.identified_monthly_usd > 0 ? (s.realized_verified_monthly_usd / s.identified_monthly_usd) * 100 : null;
  return (
    <section aria-label="Savings summary" className="grid gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <div className="accent-gradient relative overflow-hidden rounded-3xl border border-white/30 p-6 text-white shadow-[0_24px_60px_-24px_rgb(224_122_127/0.75)] sm:p-8">
        <div aria-hidden className="pointer-events-none absolute -right-16 -top-24 size-72 rounded-full bg-white/25 blur-3xl" />
        <div aria-hidden className="pointer-events-none absolute -bottom-24 left-10 size-56 rounded-full bg-[#f9d27a]/30 blur-3xl" />
        <p className="relative text-sm text-white/85">Verified realized savings, annualized</p>
        <div className="relative mt-3">
          {s ? (
            <NumberFlow
              value={s.realized_verified_annualized_usd}
              locales="en-US"
              format={{ style: "currency", currency: "USD", maximumFractionDigits: 0 }}
              className="font-display text-6xl leading-none tracking-tight sm:text-7xl"
            />
          ) : (
            <Skeleton className="h-16 w-72 bg-white/30" />
          )}
        </div>
        <p className="relative mt-4 max-w-md text-sm text-white/85">
          {s
            ? `${usd(s.realized_verified_monthly_usd, { whole: true })}/mo reconciled against Cost Explorer${capture !== null ? `, ${pct(capture, 0)} of identified waste captured` : ""}.`
            : "Reconciling against Cost Explorer…"}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-4">
        {[
          { label: "Identified / mo", value: s?.identified_monthly_usd },
          { label: "Pending in PRs / mo", value: s?.pending_pr_monthly_usd },
          { label: "Verified / mo", value: s?.realized_verified_monthly_usd },
          { label: `Savings-share fee / yr${s ? ` (${s.savings_share_pct}%)` : ""}`, value: s?.savings_share_fee_annualized_usd },
        ].map((k) => (
          <GlassPanel key={k.label} className="flex flex-col justify-between p-4">
            <p className="text-xs text-muted-foreground">{k.label}</p>
            {k.value === undefined ? (
              <Skeleton className="mt-3 h-8 w-28" />
            ) : (
              <p className="num-display mt-3 truncate text-[32px] leading-none tabular-nums">{usd(k.value, { whole: true })}</p>
            )}
          </GlassPanel>
        ))}
      </div>
    </section>
  );
}

export function LedgerView() {
  const [offset, setOffset] = useState(0);
  const summary = useLedgerSummary();
  const entries = useLedgerEntries({ limit: PAGE, offset });

  const exportBtns = (
    <>
      <Button asChild variant="outline" size="sm" className="rounded-full">
        <a href={api.ledger.exportUrl("csv")} download>
          <FileSpreadsheet /> Export CSV
        </a>
      </Button>
      <Button asChild variant="outline" size="sm" className="rounded-full">
        <a href={api.ledger.exportUrl("json")} download>
          <FileJson /> Export JSON
        </a>
      </Button>
    </>
  );

  return (
    <div className="mx-auto w-full max-w-[1320px] space-y-5 px-4 py-6 sm:px-6">
      <PageHeader eyebrow="Proof of savings" title="Savings ledger" actions={exportBtns} />

      {summary.isError ? (
        <GlassPanel>
          <ErrorState error={summary.error} onRetry={() => void summary.refetch()} title="Couldn't load the ledger summary" />
        </GlassPanel>
      ) : (
        <>
          <Hero s={summary.data} />
          <GlassPanel>
            <PanelHeader
              title="Savings over time"
              description="Monthly run-rate of verified savings versus savings still waiting in open pull requests"
              actions={
                <div className="hidden items-center gap-3 text-xs text-muted-foreground sm:flex">
                  <span className="flex items-center gap-1.5">
                    <span className="h-0.5 w-4 rounded bg-coral" /> Verified
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="h-0.5 w-4 rounded border-t border-dashed border-lilac" /> Pending
                  </span>
                </div>
              }
            />
            {summary.isPending ? <Skeleton className="m-5 h-56" /> : <Trend data={summary.data.trend} />}
          </GlassPanel>
        </>
      )}

      <GlassPanel className="overflow-hidden">
        <PanelHeader
          title="Verification entries"
          description={entries.data ? `${entries.data.total.toLocaleString("en-US")} entries, one per pull request per verification window` : "Loading entries…"}
        />
        <div className="mt-3 border-t">
          {entries.isError ? (
            <ErrorState error={entries.error} onRetry={() => void entries.refetch()} title="Couldn't load ledger entries" />
          ) : (
            <LedgerTableSection loading={entries.isPending} items={entries.data?.items ?? []} />
          )}
        </div>
        <Pager offset={offset} limit={PAGE} total={entries.data?.total ?? 0} onChange={setOffset} />
      </GlassPanel>
    </div>
  );
}

function LedgerTableSection({ loading, items }: { loading: boolean; items: LedgerEntry[] }) {
  return (
    <LedgerTable
      entries={items}
      loading={loading}
      empty={
        <EmptyState
          icon={<BadgeDollarSign className="size-5" />}
          title="No verified savings yet"
          description="Entries appear after a SnipOps pull request is merged and the cost verifier reconciles billing data."
          action={
            <Button asChild variant="outline" size="sm">
              <Link href="/prs?state=open">Review open pull requests</Link>
            </Button>
          }
        />
      }
    />
  );
}
