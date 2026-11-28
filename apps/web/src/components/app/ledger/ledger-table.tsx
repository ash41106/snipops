"use client";

import Link from "next/link";
import { FlaskConical } from "lucide-react";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { Pill, TableSkeleton } from "@/components/app/primitives";
import type { LedgerEntry } from "@/lib/api/types";
import { FINDING_LABEL, dateTime, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

export const METHOD_LABEL: Record<LedgerEntry["method"], string> = {
  ce_resource_level: "Cost Explorer · resource",
  ce_usage_type: "Cost Explorer · usage type",
  config_pricing: "Config × list price",
};

export function VarianceText({ value }: { value: number | null }) {
  if (value === null) return <span className="text-muted-foreground">—</span>;
  const tone = Math.abs(value) <= 5 ? "text-success" : Math.abs(value) <= 15 ? "text-warning" : "text-danger";
  return (
    <span className={cn("font-mono tabular-nums", tone)}>
      {value > 0 ? "+" : ""}
      {value.toFixed(1)}%
    </span>
  );
}

function Proof({ entry }: { entry: LedgerEntry }) {
  const rows = Object.entries(entry.cost_explorer_proof ?? {}).filter(([, v]) => v !== null && typeof v !== "object");
  return (
    <HoverCard openDelay={120}>
      <HoverCardTrigger asChild>
        <button className="rounded text-left text-xs underline decoration-dotted underline-offset-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
          {METHOD_LABEL[entry.method]}
        </button>
      </HoverCardTrigger>
      <HoverCardContent className="w-80 text-xs">
        <p className="mb-2 font-medium">Verification proof</p>
        {rows.length === 0 ? (
          <p className="text-muted-foreground">No proof attributes recorded.</p>
        ) : (
          <dl className="space-y-1">
            {rows.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-muted-foreground">{k.replace(/_/g, " ")}</dt>
                <dd className="truncate font-mono" title={String(v)}>
                  {String(v)}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </HoverCardContent>
    </HoverCard>
  );
}

export function LedgerTable({
  entries,
  loading,
  empty,
  showPr = true,
}: {
  entries: LedgerEntry[];
  loading?: boolean;
  empty?: React.ReactNode;
  showPr?: boolean;
}) {
  const cols = showPr ? 8 : 7;
  return (
    <div className="scroll-thin overflow-x-auto">
      <table className="w-full min-w-[880px] text-sm">
        <thead>
          <tr className="border-b text-left text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
            <th className="px-3 py-2.5 pl-5">Resource</th>
            {showPr && <th className="px-3 py-2.5">PR</th>}
            <th className="px-3 py-2.5">Window</th>
            <th className="px-3 py-2.5 text-right">Predicted / mo</th>
            <th className="px-3 py-2.5 text-right">Verified / mo</th>
            <th className="px-3 py-2.5 text-right">Variance</th>
            <th className="px-3 py-2.5">Method</th>
            <th className="px-3 py-2.5 pr-5">Verified</th>
          </tr>
        </thead>
        <tbody>
          {loading ? (
            <TableSkeleton cols={cols} rows={5} />
          ) : entries.length === 0 ? (
            <tr>
              <td colSpan={cols}>{empty}</td>
            </tr>
          ) : (
            entries.map((e) => (
              <tr key={e.id} className="border-b transition-colors last:border-0 hover:bg-foreground/[0.03]">
                <td className="max-w-60 px-3 py-2.5 pl-5">
                  <p className="truncate font-mono text-[12px] font-medium">{e.resource_name ?? e.resource_id}</p>
                  <p className="truncate text-[11px] text-muted-foreground">{FINDING_LABEL[e.finding_type]}</p>
                </td>
                {showPr && (
                  <td className="px-3 py-2.5">
                    <Link href={`/prs/${e.pr_id}`} className="font-mono text-xs hover:text-coral">
                      {e.pr_number ? `#${e.pr_number}` : "view"}
                    </Link>
                  </td>
                )}
                <td className="px-3 py-2.5">
                  <div className="flex items-center gap-1">
                    <Pill tone={e.verification_window === "T+30d" ? "good" : e.verification_window === "T+90d" ? "lilac" : "info"} mono>
                      {e.verification_window}
                    </Pill>
                    {e.simulated && (
                      <span title="Simulated verification (demo organization)" className="text-muted-foreground">
                        <FlaskConical className="size-3.5" />
                        <span className="sr-only">simulated</span>
                      </span>
                    )}
                  </div>
                </td>
                <td className="px-3 py-2.5 text-right font-mono text-[13px] tabular-nums text-muted-foreground">{usd(e.predicted_monthly_usd)}</td>
                <td className="px-3 py-2.5 text-right font-mono text-[13px] font-medium tabular-nums">{usd(e.verified_monthly_usd)}</td>
                <td className="px-3 py-2.5 text-right text-[13px]">
                  <VarianceText value={e.variance_pct} />
                </td>
                <td className="px-3 py-2.5 text-muted-foreground">
                  <Proof entry={e} />
                </td>
                <td className="whitespace-nowrap px-3 py-2.5 pr-5 text-xs text-muted-foreground">{dateTime(e.verified_at)}</td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
