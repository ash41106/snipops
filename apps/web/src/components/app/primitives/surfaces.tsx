"use client";

import NumberFlow from "@number-flow/react";
import { AlertTriangle, ChevronLeft, ChevronRight, Inbox, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/client";
import { moneyDigits, usd } from "@/lib/format";
import { cn } from "@/lib/utils";

export function GlassPanel({
  className,
  children,
  strong,
  as: Tag = "div",
  ...rest
}: React.HTMLAttributes<HTMLElement> & { strong?: boolean; as?: "div" | "section" | "article" }) {
  return (
    <Tag className={cn("glass rounded-2xl", strong && "glass-strong", className)} {...rest}>
      {children}
    </Tag>
  );
}

export function PanelHeader({
  title,
  description,
  actions,
  className,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex items-start justify-between gap-3 px-5 pt-4", className)}>
      <div className="min-w-0">
        <h3 className="text-sm font-semibold tracking-tight">{title}</h3>
        {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
      </div>
      {actions}
    </div>
  );
}

/** Static money text. For animated serif numerals use <KpiCard />. */
export function Money({
  value,
  compact,
  whole,
  className,
  suffix,
}: {
  value: number | null | undefined;
  compact?: boolean;
  whole?: boolean;
  className?: string;
  suffix?: string;
}) {
  return (
    <span className={cn("tabular-nums", className)}>
      {usd(value, { compact, whole })}
      {suffix && <span className="text-muted-foreground">{suffix}</span>}
    </span>
  );
}

export function KpiCard({
  label,
  value,
  suffix,
  hint,
  icon,
  hero,
  loading,
  className,
}: {
  label: string;
  value: number | undefined;
  suffix?: string;
  hint?: React.ReactNode;
  icon?: React.ReactNode;
  hero?: boolean;
  loading?: boolean;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-2xl p-5",
        hero
          ? "accent-gradient border border-white/30 text-white shadow-[0_20px_50px_-20px_rgb(224_122_127/0.7)]"
          : "glass",
        className,
      )}
    >
      {hero && (
        <div
          aria-hidden
          className="pointer-events-none absolute -right-10 -top-16 size-56 rounded-full bg-white/25 blur-3xl"
        />
      )}
      <div className={cn("relative flex items-center justify-between text-xs font-medium", hero ? "text-white/85" : "text-muted-foreground")}>
        <span>{label}</span>
        {icon}
      </div>
      <div className="relative mt-3 flex items-baseline gap-1.5">
        {loading || value === undefined ? (
          <Skeleton className={cn("h-11 w-40", hero && "bg-white/30")} />
        ) : (
          <NumberFlow
            value={value}
            locales="en-US"
            format={{ style: "currency", currency: "USD", minimumFractionDigits: moneyDigits(value), maximumFractionDigits: moneyDigits(value) }}
            className="font-display text-[44px] leading-none tracking-tight"
          />
        )}
        {suffix && <span className={cn("text-sm", hero ? "text-white/80" : "text-muted-foreground")}>{suffix}</span>}
      </div>
      {hint && <div className={cn("relative mt-3 text-xs", hero ? "text-white/85" : "text-muted-foreground")}>{hint}</div>}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
  icon,
  className,
}: {
  title: string;
  description?: string;
  action?: React.ReactNode;
  icon?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center gap-3 px-6 py-14 text-center", className)}>
      <div className="grid size-11 place-items-center rounded-full bg-foreground/5 text-muted-foreground">
        {icon ?? <Inbox className="size-5" />}
      </div>
      <div>
        <p className="text-sm font-semibold">{title}</p>
        {description && <p className="mx-auto mt-1 max-w-sm text-xs text-muted-foreground">{description}</p>}
      </div>
      {action}
    </div>
  );
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Something went wrong.";
}

export function ErrorState({
  error,
  onRetry,
  title = "Couldn't load this",
  className,
}: {
  error?: unknown;
  onRetry?: () => void;
  title?: string;
  className?: string;
}) {
  const status = error instanceof ApiError ? error.status : null;
  const hint =
    status === 401
      ? "Your session expired. Sign in again to continue."
      : status === 403
        ? "Your role doesn't allow this."
        : status === 404
          ? "It may have been removed or belongs to another organization."
          : status === null || status >= 500
            ? "Check that the SnipOps API is reachable, then retry."
            : null;
  return (
    <div className={cn("flex flex-col items-center gap-3 px-6 py-12 text-center", className)} role="alert">
      <div className="grid size-11 place-items-center rounded-full bg-danger/12 text-danger">
        <AlertTriangle className="size-5" />
      </div>
      <div>
        <p className="text-sm font-semibold">{title}</p>
        <p className="mx-auto mt-1 max-w-md text-xs text-muted-foreground">{errorMessage(error)}</p>
        {hint && <p className="mx-auto mt-1 max-w-md text-xs text-muted-foreground">{hint}</p>}
      </div>
      <div className="flex gap-2">
        {onRetry && (
          <Button variant="outline" size="sm" onClick={onRetry}>
            <RefreshCw /> Retry
          </Button>
        )}
        {status === 401 && (
          <Button size="sm" asChild>
            <a href="/login">Sign in</a>
          </Button>
        )}
      </div>
    </div>
  );
}

/** Black pill CTA from the brand reference (inverts to porcelain in Obsidian mode). */
export const blackPill =
  "rounded-full bg-[#221b1a] px-3.5 text-[#fbf6f1] hover:bg-[#221b1a]/85 dark:bg-[#f5ece6] dark:text-[#15110f] dark:hover:bg-[#f5ece6]/85";

export function PageHeader({
  eyebrow,
  title,
  meta,
  actions,
  className,
}: {
  eyebrow: string;
  title: React.ReactNode;
  meta?: React.ReactNode;
  actions?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-wrap items-end justify-between gap-3", className)}>
      <div className="min-w-0">
        <p className="text-xs font-medium uppercase tracking-[0.14em] text-muted-foreground">{eyebrow}</p>
        <h1 className="font-display text-4xl leading-tight tracking-tight">
          {title}
          {meta !== undefined && <span className="ml-2 text-2xl text-muted-foreground">{meta}</span>}
        </h1>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Pager({
  offset,
  limit,
  total,
  onChange,
  className,
}: {
  offset: number;
  limit: number;
  total: number;
  onChange: (offset: number) => void;
  className?: string;
}) {
  if (total <= limit) return null;
  return (
    <div className={cn("flex items-center justify-between border-t px-5 py-2.5 text-xs text-muted-foreground", className)}>
      <span className="font-mono tabular-nums">
        {offset + 1}–{Math.min(offset + limit, total)} of {total}
      </span>
      <div className="flex gap-1">
        <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          <ChevronLeft />
        </Button>
        <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}>
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}

/** Skeleton rows for a table body while the first page loads. */
export function TableSkeleton({ rows = 6, cols }: { rows?: number; cols: number }) {
  return (
    <>
      {Array.from({ length: rows }, (_, i) => (
        <tr key={i} className="border-b last:border-0">
          <td colSpan={cols} className="px-5 py-3">
            <Skeleton className="h-7 w-full" />
          </td>
        </tr>
      ))}
    </>
  );
}
