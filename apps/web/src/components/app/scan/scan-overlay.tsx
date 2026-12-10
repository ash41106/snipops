"use client";

import { useEffect } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { ArrowRight, Check, Loader2, Minimize2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { stepDetailChips } from "@/components/app/primitives";
import { useMe } from "@/lib/queries";
import type { Job, JobStep } from "@/lib/api/types";
import { cn } from "@/lib/utils";
import { useScan } from "./scan-provider";

/** Canonical pipeline order; labels/status/detail always come from the live job when present. */
const PIPELINE: { key: string; label: string }[] = [
  { key: "scanning_aws", label: "Scanning AWS inventory" },
  { key: "running_ml", label: "Running ML workload analysis" },
  { key: "mapping_iac", label: "Mapping resources to Terraform" },
  { key: "calculating_blast_radius", label: "Calculating blast radius" },
  { key: "completed", label: "Finalizing findings" },
];

function mergeSteps(job: Job | undefined): JobStep[] {
  const byKey = new Map((job?.steps ?? []).map((s) => [s.key, s]));
  const base: JobStep[] = PIPELINE.map((p) => {
    return (
      byKey.get(p.key) ?? {
        key: p.key,
        label: p.label,
        status: "pending" as const,
        started_at: null,
        finished_at: null,
        detail: null,
      }
    );
  });
  const extra = (job?.steps ?? []).filter((s) => !PIPELINE.some((p) => p.key === s.key));
  return [...base.slice(0, -1), ...extra, base[base.length - 1]];
}

function resultChips(result: Job["result"]): { k: string; v: string }[] {
  if (!result) return [];
  return Object.entries(result)
    .filter(([, v]) => typeof v === "number")
    .slice(0, 4)
    .map(([k, v]) => ({ k: k.replace(/_/g, " "), v: (v as number).toLocaleString("en-US") }));
}

export function ScanOverlay() {
  const { overlayOpen, job, closeOverlay, startScan } = useScan();
  const me = useMe();
  const reduce = useReducedMotion();
  const status = job?.status;
  const done = status === "completed";
  const failed = status === "failed";
  const steps = mergeSteps(job);
  const pct = done ? 100 : Math.round(job?.progress_pct ?? 0);
  const orgName = me.data?.org.name ?? "your cloud";
  const foundFindings = typeof job?.result?.findings === "number" ? job.result.findings : null;

  useEffect(() => {
    if (!overlayOpen) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && closeOverlay();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [overlayOpen, closeOverlay]);

  return (
    <AnimatePresence>
      {overlayOpen && (
        <motion.div
          key="scan-overlay"
          role="dialog"
          aria-modal="true"
          aria-label="Live scan in progress"
          className="fixed inset-0 z-[70] grid place-items-center overflow-y-auto p-4"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={reduce ? { opacity: 0 } : { opacity: 0, scale: 1.04, filter: "blur(14px)" }}
          transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
        >
          <div className="app-canvas absolute inset-0 opacity-95 backdrop-blur-2xl" aria-hidden />
          <div
            aria-hidden
            className="absolute inset-0 bg-[radial-gradient(40rem_28rem_at_50%_40%,color-mix(in_oklab,var(--coral)_18%,transparent),transparent_70%)]"
          />

          <motion.div
            className="glass glass-strong relative w-full max-w-xl rounded-3xl p-6 shadow-2xl sm:p-8"
            initial={reduce ? false : { y: 24, scale: 0.97, opacity: 0 }}
            animate={{ y: 0, scale: 1, opacity: 1 }}
            transition={{ delay: 0.08, duration: 0.55, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="absolute right-3 top-3 flex gap-1">
              <Button variant="ghost" size="icon-sm" onClick={closeOverlay} aria-label={done ? "Close" : "Run in background"}>
                {done || failed ? <X /> : <Minimize2 />}
              </Button>
            </div>

            <div className="flex items-center gap-4">
              <Radar done={done} failed={failed} pct={pct} reduce={!!reduce} />
              <div className="min-w-0">
                <p className="text-xs font-medium uppercase tracking-[0.14em] text-muted-foreground">
                  {done ? "Scan complete" : failed ? "Scan failed" : "Agent working"}
                </p>
                <h2 className="font-display text-3xl leading-tight tracking-tight sm:text-4xl">
                  {done && foundFindings === 0 ? (
                    <>
                      No waste, <em className="text-coral">yet.</em>
                    </>
                  ) : done ? (
                    <>
                      Waste, <em className="text-coral">found.</em>
                    </>
                  ) : failed ? (
                    "Something broke."
                  ) : (
                    <>
                      Reading <em className="text-coral">{orgName}</em>
                    </>
                  )}
                </h2>
              </div>
            </div>

            <ol className="mt-7 space-y-1">
              {steps.map((s, i) => {
                const chips = stepDetailChips(s.detail);
                const active = s.status === "running";
                return (
                  <motion.li
                    key={s.key}
                    layout={!reduce}
                    className={cn(
                      "flex gap-3 rounded-xl px-3 py-2.5 transition-colors",
                      active && "bg-coral/10 ring-1 ring-coral/25",
                    )}
                  >
                    <StepDot status={s.status} index={i} />
                    <div className="min-w-0 flex-1">
                      <p className={cn("text-sm", s.status === "pending" ? "text-muted-foreground" : "font-medium")}>{s.label}</p>
                      {chips.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {chips.map((c, ci) => (
                            <span key={ci} className="rounded-md bg-foreground/5 px-1.5 py-0.5 font-mono text-[11px]">
                              {c.k && <span className="mr-1 text-muted-foreground">{c.k}</span>}
                              {c.v}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  </motion.li>
                );
              })}
            </ol>

            <div className="mt-5 h-1.5 overflow-hidden rounded-full bg-foreground/8">
              <motion.div
                className="accent-gradient h-full rounded-full"
                initial={false}
                animate={{ width: `${pct}%` }}
                transition={{ duration: 0.5, ease: "easeOut" }}
              />
            </div>

            <div className="mt-5 flex min-h-8 items-center justify-between gap-3">
              {done ? (
                <>
                  <div className="flex flex-wrap gap-1.5">
                    {resultChips(job?.result ?? null).map((c) => (
                      <span key={c.k} className="rounded-full bg-success/12 px-2.5 py-1 text-xs">
                        <span className="font-mono font-semibold">{c.v}</span> <span className="text-muted-foreground">{c.k}</span>
                      </span>
                    ))}
                  </div>
                  <Button onClick={closeOverlay} className="rounded-full bg-[#221b1a] px-4 text-[#fbf6f1] hover:bg-[#221b1a]/85 dark:bg-[#f5ece6] dark:text-[#15110f]">
                    Reveal dashboard <ArrowRight />
                  </Button>
                </>
              ) : failed ? (
                <>
                  <p className="text-xs text-danger">{job?.error ?? "The scan failed. Check the API logs and retry."}</p>
                  <Button size="sm" onClick={() => void startScan()}>
                    Retry scan
                  </Button>
                </>
              ) : (
                <p className="text-xs text-muted-foreground">
                  Press <kbd className="rounded border px-1 font-mono">Esc</kbd> to keep scanning in the background.
                </p>
              )}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

function StepDot({ status, index }: { status: JobStep["status"]; index: number }) {
  return (
    <span
      className={cn(
        "mt-0.5 grid size-6 shrink-0 place-items-center rounded-full text-[11px] font-medium ring-1 ring-inset",
        status === "completed" && "bg-success text-white ring-success",
        status === "running" && "bg-coral text-white ring-coral",
        status === "failed" && "bg-danger text-white ring-danger",
        status === "pending" && "bg-muted text-muted-foreground ring-border",
      )}
    >
      {status === "completed" ? <Check className="size-3.5" /> : status === "running" ? <Loader2 className="size-3.5 animate-spin" /> : status === "failed" ? <X className="size-3.5" /> : index + 1}
    </span>
  );
}

function Radar({ done, failed, pct, reduce }: { done: boolean; failed: boolean; pct: number; reduce: boolean }) {
  return (
    <div className="relative grid size-20 shrink-0 place-items-center">
      {!done && !failed && !reduce &&
        [0, 1, 2].map((i) => (
          <span
            key={i}
            aria-hidden
            className="absolute inset-3 rounded-full border border-coral/50"
            style={{ animation: `snip-pulse-ring 2.4s ${i * 0.8}s cubic-bezier(0.2,0.6,0.3,1) infinite` }}
          />
        ))}
      {done && !reduce && (
        <motion.span
          aria-hidden
          className="absolute inset-0 rounded-full border-2 border-success"
          initial={{ scale: 0.6, opacity: 0.9 }}
          animate={{ scale: 2.2, opacity: 0 }}
          transition={{ duration: 1.1, ease: "easeOut" }}
        />
      )}
      <div
        className={cn(
          "relative grid size-14 place-items-center rounded-full text-white shadow-lg",
          failed ? "bg-danger" : done ? "bg-success" : "accent-gradient",
        )}
      >
        {done ? <Check className="size-6" /> : failed ? <X className="size-6" /> : <span className="font-mono text-sm font-semibold tabular-nums">{pct}</span>}
      </div>
    </div>
  );
}
