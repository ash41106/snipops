"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  createColumnHelper,
  flexRender,
  rowSortingFeature,
  tableFeatures,
  useTable,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, ChevronsUpDown, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, EnvBadge, ErrorState, GlassPanel, IacBadge, SafetyPill, StatusBadge, WorkloadBadge } from "@/components/app/primitives";
import { isTypingTarget } from "@/hooks/use-shortcuts";
import type { FindingFilters, FindingSummary } from "@/lib/api/types";
import { ENV_LABEL, FINDING_LABEL, RESOURCE_LABEL, STATUS_LABEL, usd } from "@/lib/format";
import { useFindings } from "@/lib/queries";
import { cn } from "@/lib/utils";

const PAGE = 25;
const _features = tableFeatures({ rowSortingFeature });
const col = createColumnHelper<typeof _features, FindingSummary>();

const columns = [
  col.display({
    id: "resource",
    header: "Resource",
    cell: ({ row }) => (
      <div className="min-w-0">
        <p className="truncate font-mono text-[13px] font-medium">{row.original.resource.name ?? row.original.resource.resource_id}</p>
        <p className="truncate font-mono text-[11px] text-muted-foreground">{row.original.resource.resource_id}</p>
      </div>
    ),
  }),
  col.display({
    id: "type",
    header: "Type",
    cell: ({ row }) => (
      <div>
        <p className="text-[13px]">{FINDING_LABEL[row.original.finding_type]}</p>
        <p className="text-[11px] text-muted-foreground">{RESOURCE_LABEL[row.original.resource.resource_type]}</p>
      </div>
    ),
  }),
  col.display({ id: "env", header: "Env", cell: ({ row }) => <EnvBadge env={row.original.resource.environment} /> }),
  col.display({ id: "workload", header: "Workload", cell: ({ row }) => <WorkloadBadge workload={row.original.workload_class} /> }),
  col.display({
    id: "savings",
    header: "Savings / mo",
    enableSorting: true,
    cell: ({ row }) => (
      <span className="font-mono text-[13px] font-medium tabular-nums">{usd(row.original.monthly_savings_usd, { whole: true })}</span>
    ),
  }),
  col.display({
    id: "safety",
    header: "Safety",
    enableSorting: true,
    cell: ({ row }) => <SafetyPill score={row.original.safety_score} />,
  }),
  col.display({ id: "iac", header: "IaC mapping", cell: ({ row }) => <IacBadge iac={row.original.iac} /> }),
  col.display({ id: "status", header: "Status", cell: ({ row }) => <StatusBadge status={row.original.status} /> }),
];

const ALL = "__all";

function FilterSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: [string, string][];
}) {
  return (
    <Select value={value || ALL} onValueChange={(v) => onChange(v === ALL ? "" : v)}>
      <SelectTrigger size="sm" aria-label={label} className="h-8 min-w-32 rounded-full bg-card/60 text-xs">
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{label}: all</SelectItem>
        {options.map(([v, l]) => (
          <SelectItem key={v} value={v}>
            {l}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function FindingsView() {
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const searchRef = useRef<HTMLInputElement>(null);

  const get = (k: string) => sp.get(k) ?? "";
  const filters: FindingFilters = useMemo(
    () => ({
      status: get("status") as FindingFilters["status"],
      finding_type: get("type") as FindingFilters["finding_type"],
      environment: get("env") as FindingFilters["environment"],
      resource_type: get("resource") as FindingFilters["resource_type"],
      min_savings: sp.get("min_savings") ? Number(sp.get("min_savings")) : undefined,
      min_safety_score: sp.get("min_safety") ? Number(sp.get("min_safety")) : undefined,
      q: get("q") || undefined,
      sort: (get("sort") || "savings") as FindingFilters["sort"],
      order: (get("order") || "desc") as "asc" | "desc",
      limit: PAGE,
      offset: Number(get("offset") || 0),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sp],
  );

  const setParams = useCallback(
    (patch: Record<string, string | number | undefined>, keepOffset = false) => {
      const next = new URLSearchParams(sp.toString());
      for (const [k, v] of Object.entries(patch)) {
        if (v === undefined || v === "") next.delete(k);
        else next.set(k, String(v));
      }
      if (!keepOffset) next.delete("offset");
      const qs = next.toString();
      router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    },
    [sp, router, pathname],
  );

  // Debounced search box
  const [qInput, setQInput] = useState(get("q"));
  useEffect(() => setQInput(get("q")), [sp]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (qInput === get("q")) return;
    const t = setTimeout(() => setParams({ q: qInput }), 300);
    return () => clearTimeout(t);
  }, [qInput]); // eslint-disable-line react-hooks/exhaustive-deps

  const query = useFindings(filters);
  const items = useMemo(() => query.data?.items ?? [], [query.data]);
  const total = query.data?.total ?? 0;

  const sorting: SortingState = [{ id: filters.sort === "safety" ? "safety" : filters.sort === "created" ? "created" : "savings", desc: filters.order !== "asc" }];
  const table = useTable<typeof _features, FindingSummary>({
    features: _features,
    columns,
    data: items,
    manualSorting: true,
    state: { sorting },
    onSortingChange: (u) => {
      const next = typeof u === "function" ? u(sorting) : u;
      const s = next[0];
      if (!s) return setParams({ sort: undefined, order: undefined });
      setParams({ sort: s.id, order: s.desc ? "desc" : "asc" });
    },
    getRowId: (r) => r.id,
  });

  // j/k/enter navigation
  const [cursor, setCursor] = useState(0);
  useEffect(() => setCursor(0), [items]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "/" && !isTypingTarget(e.target)) {
        e.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (isTypingTarget(e.target) || items.length === 0) return;
      if (e.key === "j") setCursor((c) => Math.min(c + 1, items.length - 1));
      else if (e.key === "k") setCursor((c) => Math.max(c - 1, 0));
      else if (e.key === "Enter") router.push(`/findings/${items[cursor]?.id}`);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, cursor, router]);
  useEffect(() => {
    document.querySelector(`[data-row-index="${cursor}"]`)?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  const active = ["status", "type", "env", "resource", "min_savings", "min_safety", "q"].some((k) => sp.get(k));
  const offset = filters.offset ?? 0;

  return (
    <div className="mx-auto w-full max-w-[1400px] space-y-4 px-4 py-6 sm:px-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-muted-foreground">Waste findings explorer</p>
          <h1 className="font-display text-4xl leading-tight tracking-tight">
            Findings{" "}
            <span className="text-2xl text-muted-foreground">{query.data ? total.toLocaleString("en-US") : ""}</span>
          </h1>
        </div>
        <p className="hidden text-xs text-muted-foreground md:block">
          <kbd className="rounded border px-1 font-mono">J</kbd> <kbd className="rounded border px-1 font-mono">K</kbd> move ·{" "}
          <kbd className="rounded border px-1 font-mono">Enter</kbd> open · <kbd className="rounded border px-1 font-mono">/</kbd> search
        </p>
      </div>

      <GlassPanel className="flex flex-wrap items-center gap-2 p-3">
        <div className="relative min-w-52 flex-1 basis-60">
          <Search className="pointer-events-none absolute left-2.5 top-2 size-4 text-muted-foreground" />
          <Input
            ref={searchRef}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            placeholder="Search resource id, name, tag…"
            aria-label="Search findings"
            className="h-8 rounded-full bg-card/60 pl-8 text-sm"
          />
        </div>
        <FilterSelect label="Status" value={get("status")} onChange={(v) => setParams({ status: v })} options={Object.entries(STATUS_LABEL)} />
        <FilterSelect label="Finding" value={get("type")} onChange={(v) => setParams({ type: v })} options={Object.entries(FINDING_LABEL)} />
        <FilterSelect label="Env" value={get("env")} onChange={(v) => setParams({ env: v })} options={Object.entries(ENV_LABEL)} />
        <FilterSelect label="Resource" value={get("resource")} onChange={(v) => setParams({ resource: v })} options={Object.entries(RESOURCE_LABEL)} />
        <Input
          type="number"
          min={0}
          inputMode="decimal"
          placeholder="Min $/mo"
          aria-label="Minimum monthly savings"
          defaultValue={get("min_savings")}
          key={`ms-${get("min_savings")}`}
          onBlur={(e) => setParams({ min_savings: e.target.value })}
          onKeyDown={(e) => e.key === "Enter" && setParams({ min_savings: e.currentTarget.value })}
          className="h-8 w-28 rounded-full bg-card/60 text-xs"
        />
        <Input
          type="number"
          min={0}
          max={1}
          step={0.05}
          inputMode="decimal"
          placeholder="Min safety"
          aria-label="Minimum safety score"
          defaultValue={get("min_safety")}
          key={`mf-${get("min_safety")}`}
          onBlur={(e) => setParams({ min_safety: e.target.value })}
          onKeyDown={(e) => e.key === "Enter" && setParams({ min_safety: e.currentTarget.value })}
          className="h-8 w-28 rounded-full bg-card/60 text-xs"
        />
        {active && (
          <Button variant="ghost" size="sm" onClick={() => router.replace(pathname, { scroll: false })}>
            <X /> Clear
          </Button>
        )}
      </GlassPanel>

      <GlassPanel className="overflow-hidden">
        {query.isError ? (
          <ErrorState error={query.error} onRetry={() => void query.refetch()} title="Couldn't load findings" />
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="w-full min-w-[980px] text-sm" aria-busy={query.isFetching}>
              <thead>
                {table.getHeaderGroups().map((hg) => (
                  <tr key={hg.id} className="border-b text-left text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                    {hg.headers.map((h) => {
                      const sortable = h.column.getCanSort();
                      const dir = h.column.getIsSorted();
                      return (
                        <th key={h.id} className={cn("px-3 py-2.5 first:pl-5 last:pr-5", h.column.id === "savings" && "text-right")} aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : undefined}>
                          {sortable ? (
                            <button onClick={h.column.getToggleSortingHandler()} className="inline-flex items-center gap-1 uppercase tracking-wider hover:text-foreground">
                              {flexRender(h.column.columnDef.header, h.getContext())}
                              {dir === "asc" ? <ArrowUp className="size-3" /> : dir === "desc" ? <ArrowDown className="size-3" /> : <ChevronsUpDown className="size-3 opacity-50" />}
                            </button>
                          ) : (
                            flexRender(h.column.columnDef.header, h.getContext())
                          )}
                        </th>
                      );
                    })}
                  </tr>
                ))}
              </thead>
              <tbody className={cn(query.isFetching && !query.isPending && "opacity-70 transition-opacity")}>
                {query.isPending ? (
                  Array.from({ length: 8 }, (_, i) => (
                    <tr key={i} className="border-b">
                      <td colSpan={columns.length} className="px-5 py-3">
                        <Skeleton className="h-7 w-full" />
                      </td>
                    </tr>
                  ))
                ) : items.length === 0 ? (
                  <tr>
                    <td colSpan={columns.length}>
                      <EmptyState
                        title={active ? "No findings match these filters" : "No findings yet"}
                        description={active ? "Loosen a filter or clear them all." : "Run a scan to discover idle and over-provisioned resources."}
                        action={active ? <Button variant="outline" size="sm" onClick={() => router.replace(pathname)}>Clear filters</Button> : undefined}
                      />
                    </td>
                  </tr>
                ) : (
                  table.getRowModel().rows.map((row, i) => (
                    <tr
                      key={row.id}
                      data-row-index={i}
                      onClick={() => router.push(`/findings/${row.original.id}`)}
                      onMouseEnter={() => setCursor(i)}
                      className={cn("cursor-pointer border-b last:border-0 transition-colors hover:bg-foreground/[0.03]", cursor === i && "bg-coral/[0.07] shadow-[inset_2px_0_0_var(--coral)]")}
                    >
                      {row.getAllCells().map((cell, ci) => (
                        <td key={cell.id} className={cn("px-3 py-2.5 first:pl-5 last:pr-5", cell.column.id === "savings" && "text-right", ci === 0 && "max-w-60")}>
                          {ci === 0 ? (
                            <Link href={`/findings/${row.original.id}`} onClick={(e) => e.stopPropagation()} className="block outline-none focus-visible:underline">
                              {flexRender(cell.column.columnDef.cell, cell.getContext())}
                            </Link>
                          ) : (
                            flexRender(cell.column.columnDef.cell, cell.getContext())
                          )}
                        </td>
                      ))}
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}
        {total > PAGE && (
          <div className="flex items-center justify-between border-t px-5 py-2.5 text-xs text-muted-foreground">
            <span className="font-mono tabular-nums">
              {offset + 1}–{Math.min(offset + PAGE, total)} of {total}
            </span>
            <div className="flex gap-1">
              <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={offset === 0} onClick={() => setParams({ offset: Math.max(0, offset - PAGE) }, true)}>
                <ChevronLeft />
              </Button>
              <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={offset + PAGE >= total} onClick={() => setParams({ offset: offset + PAGE }, true)}>
                <ChevronRight />
              </Button>
            </div>
          </div>
        )}
      </GlassPanel>
    </div>
  );
}
