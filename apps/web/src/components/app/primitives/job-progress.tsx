"use client";

import { Check, Circle, Loader2, X } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import type { Job, JobStep } from "@/lib/api/types";
import { cn } from "@/lib/utils";

/** Renders `detail` honestly: strings verbatim, numeric/string object entries as chips. */
export function stepDetailChips(detail: JobStep["detail"]): { k: string; v: string }[] {
  if (!detail) return [];
  if (typeof detail === "string") return [{ k: "", v: detail }];
  return Object.entries(detail)
    .filter(([, v]) => typeof v === "number" || typeof v === "string" || typeof v === "boolean")
    .map(([k, v]) => ({ k: k.replace(/_/g, " "), v: typeof v === "number" ? v.toLocaleString("en-US") : String(v) }));
}

function Icon({ status }: { status: JobStep["status"] }) {
  if (status === "completed") return <Check className="size-3.5" />;
  if (status === "running") return <Loader2 className="size-3.5 animate-spin" />;
  if (status === "failed") return <X className="size-3.5" />;
  return <Circle className="size-2.5" />;
}

export function JobProgress({
  job,
  className,
  showBar = true,
  pendingLabel = "Waiting for the worker to pick this up…",
}: {
  job: Job | undefined;
  className?: string;
  showBar?: boolean;
  pendingLabel?: string;
}) {
  if (!job || job.steps.length === 0) {
    return (
      <div className={cn("space-y-3", className)}>
        {showBar && <Progress value={job?.progress_pct ?? 0} />}
        <p className="text-xs text-muted-foreground">{job?.status === "failed" ? (job.error ?? "Job failed.") : pendingLabel}</p>
      </div>
    );
  }
  return (
    <div className={cn("space-y-4", className)}>
      {showBar && (
        <div className="flex items-center gap-3">
          <Progress value={job.progress_pct} className="flex-1" />
          <span className="w-10 text-right font-mono text-xs tabular-nums text-muted-foreground">{Math.round(job.progress_pct)}%</span>
        </div>
      )}
      <ol className="relative space-y-3">
        {job.steps.map((s, i) => {
          const chips = stepDetailChips(s.detail);
          return (
            <li key={s.key} className="relative flex gap-3">
              {i < job.steps.length - 1 && <span aria-hidden className="absolute left-[11px] top-6 h-[calc(100%-0.25rem)] w-px bg-border" />}
              <span
                className={cn(
                  "z-10 mt-0.5 grid size-6 shrink-0 place-items-center rounded-full ring-1 ring-inset",
                  s.status === "completed" && "bg-success/15 text-success ring-success/30",
                  s.status === "running" && "bg-coral/15 text-coral ring-coral/40",
                  s.status === "failed" && "bg-danger/15 text-danger ring-danger/40",
                  s.status === "pending" && "bg-muted text-muted-foreground ring-border",
                )}
              >
                <Icon status={s.status} />
              </span>
              <div className="min-w-0 flex-1 pb-1">
                <p className={cn("text-sm", s.status === "pending" ? "text-muted-foreground" : "font-medium")}>{s.label}</p>
                {chips.length > 0 && (
                  <div className="mt-1 flex flex-wrap gap-1">
                    {chips.map((c, ci) => (
                      <span key={ci} className="rounded-md bg-foreground/5 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                        {c.k && <span className="mr-1 opacity-70">{c.k}</span>}
                        <span className="text-foreground">{c.v}</span>
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      {job.status === "failed" && job.error && <p className="rounded-lg bg-danger/10 p-2.5 text-xs text-danger">{job.error}</p>}
    </div>
  );
}
