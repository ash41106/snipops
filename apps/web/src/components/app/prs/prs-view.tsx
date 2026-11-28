"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { CheckCircle2, GitPullRequest, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  EmptyState,
  ErrorState,
  GlassPanel,
  PageHeader,
  Pager,
  PrStateBadge,
  TableSkeleton,
} from "@/components/app/primitives";
import { isTypingTarget } from "@/hooks/use-shortcuts";
import { FINDING_LABEL, relTime, usd } from "@/lib/format";
import { usePrs } from "@/lib/queries";
import { cn } from "@/lib/utils";

const PAGE = 25;

/** UI filter → comma-separated `state` query (real and demo-simulated states). */
const FILTERS = {
  all: { label: "All", state: undefined },
  open: { label: "Open", state: "open,simulated_open" },
  merged: { label: "Merged", state: "merged,simulated_merged" },
  closed: { label: "Closed", state: "closed" },
} as const;
type FilterKey = keyof typeof FILTERS;

const COLS = 7;

export function PrsView() {
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const fParam = sp.get("state") as FilterKey | null;
  const filter: FilterKey = fParam && fParam in FILTERS ? fParam : "all";
  const offset = Number(sp.get("offset") ?? 0) || 0;

  const q = usePrs({ state: FILTERS[filter].state, limit: PAGE, offset });
  const items = useMemo(() => q.data?.items ?? [], [q.data]);
  const total = q.data?.total ?? 0;

  const setParams = (patch: Record<string, string | undefined>) => {
    const next = new URLSearchParams(sp.toString());
    for (const [k, v] of Object.entries(patch)) {
      if (!v || (k === "state" && v === "all") || (k === "offset" && v === "0")) next.delete(k);
      else next.set(k, v);
    }
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  };

  const [cursor, setCursor] = useState(0);
  useEffect(() => setCursor(0), [items]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target) || items.length === 0) return;
      if (e.key === "j") setCursor((c) => Math.min(c + 1, items.length - 1));
      else if (e.key === "k") setCursor((c) => Math.max(c - 1, 0));
      else if (e.key === "Enter" && items[cursor]) router.push(`/prs/${items[cursor].id}`);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, cursor, router]);

  const pendingSavings = items.filter((p) => p.pr_state === "open" || p.pr_state === "simulated_open").reduce((a, p) => a + p.monthly_savings_usd, 0);

  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-4 px-4 py-6 sm:px-6">
      <PageHeader
        eyebrow="Verified remediation"
        title="Pull requests"
        meta={q.data ? total.toLocaleString("en-US") : undefined}
        actions={
          <p className="hidden text-xs text-muted-foreground md:block">
            <kbd className="rounded border px-1 font-mono">J</kbd> <kbd className="rounded border px-1 font-mono">K</kbd> move ·{" "}
            <kbd className="rounded border px-1 font-mono">Enter</kbd> open
          </p>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-3">
        <ToggleGroup
          type="single"
          value={filter}
          onValueChange={(v) => v && setParams({ state: v, offset: undefined })}
          aria-label="Filter by state"
          className="rounded-full bg-foreground/[0.05] p-1"
        >
          {(Object.keys(FILTERS) as FilterKey[]).map((k) => (
            <ToggleGroupItem key={k} value={k} className="h-7 rounded-full px-3.5 text-xs data-[state=on]:bg-background data-[state=on]:shadow-sm">
              {FILTERS[k].label}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        {pendingSavings > 0 && (
          <p className="text-xs text-muted-foreground">
            <span className="font-mono text-foreground tabular-nums">{usd(pendingSavings, { whole: true })}/mo</span> waiting on review in this page
          </p>
        )}
      </div>

      <GlassPanel className="overflow-hidden">
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load pull requests" />
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="w-full min-w-[920px] text-sm" aria-busy={q.isFetching}>
              <thead>
                <tr className="border-b text-left text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                  <th className="px-3 py-2.5 pl-5">Pull request</th>
                  <th className="px-3 py-2.5">Resource</th>
                  <th className="px-3 py-2.5">State</th>
                  <th className="px-3 py-2.5">Validation</th>
                  <th className="px-3 py-2.5 text-right">Savings / mo</th>
                  <th className="px-3 py-2.5">Opened</th>
                  <th className="px-3 py-2.5 pr-5">By</th>
                </tr>
              </thead>
              <tbody className={cn(q.isFetching && !q.isPending && "opacity-70 transition-opacity")}>
                {q.isPending ? (
                  <TableSkeleton cols={COLS} rows={7} />
                ) : items.length === 0 ? (
                  <tr>
                    <td colSpan={COLS}>
                      <EmptyState
                        icon={<GitPullRequest className="size-5" />}
                        title={filter === "all" ? "No pull requests yet" : `No ${FILTERS[filter].label.toLowerCase()} pull requests`}
                        description={filter === "all" ? "Open a verified PR from any finding that clears the safety gate." : "Switch the filter to see the rest."}
                        action={
                          filter === "all" ? (
                            <Button asChild variant="outline" size="sm">
                              <Link href="/findings?status=open&sort=savings">Browse open findings</Link>
                            </Button>
                          ) : (
                            <Button variant="outline" size="sm" onClick={() => setParams({ state: "all", offset: undefined })}>
                              Show all
                            </Button>
                          )
                        }
                      />
                    </td>
                  </tr>
                ) : (
                  items.map((p, i) => (
                    <tr
                      key={p.id}
                      data-row-index={i}
                      onClick={() => router.push(`/prs/${p.id}`)}
                      onMouseEnter={() => setCursor(i)}
                      className={cn(
                        "cursor-pointer border-b transition-colors last:border-0 hover:bg-foreground/[0.03]",
                        cursor === i && "bg-coral/[0.07] shadow-[inset_2px_0_0_var(--coral)]",
                      )}
                    >
                      <td className="max-w-[26rem] px-3 py-2.5 pl-5">
                        <Link href={`/prs/${p.id}`} onClick={(e) => e.stopPropagation()} className="block outline-none focus-visible:underline">
                          <p className="truncate text-[13px] font-medium">{p.title}</p>
                          <p className="truncate font-mono text-[11px] text-muted-foreground">
                            {p.repo_full_name}
                            {p.pr_number ? ` #${p.pr_number}` : ""} · {p.branch_name}
                          </p>
                        </Link>
                      </td>
                      <td className="max-w-56 px-3 py-2.5">
                        <p className="truncate font-mono text-[12px]">{p.resource_name ?? p.resource_id}</p>
                        <p className="truncate text-[11px] text-muted-foreground">{FINDING_LABEL[p.finding_type]}</p>
                      </td>
                      <td className="px-3 py-2.5">
                        <PrStateBadge state={p.pr_state} />
                      </td>
                      <td className="px-3 py-2.5">
                        {p.validation_passed ? (
                          <span className="inline-flex items-center gap-1 text-xs text-success">
                            <CheckCircle2 className="size-3.5" /> passed
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-xs text-danger">
                            <XCircle className="size-3.5" /> failed
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-[13px] font-medium tabular-nums">{usd(p.monthly_savings_usd, { whole: true })}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-xs text-muted-foreground">{relTime(p.created_at)}</td>
                      <td className="max-w-44 truncate px-3 py-2.5 pr-5 text-xs text-muted-foreground">{p.created_by_email ?? "SnipOps"}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}
        <Pager offset={offset} limit={PAGE} total={total} onChange={(o) => setParams({ offset: String(o) })} />
      </GlassPanel>
    </div>
  );
}
