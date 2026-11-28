"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "@/lib/api/client";
import type { Job } from "@/lib/api/types";
import { errorMessage } from "@/components/app/primitives";
import { qk, useDashboard, useScanJob } from "@/lib/queries";
import { ScanOverlay } from "./scan-overlay";

interface ScanCtx {
  job: Job | undefined;
  jobId: string | null;
  isRunning: boolean;
  starting: boolean;
  overlayOpen: boolean;
  startScan: () => Promise<void>;
  openOverlay: () => void;
  closeOverlay: () => void;
}

const Ctx = createContext<ScanCtx | null>(null);
export const useScan = (): ScanCtx => {
  const c = useContext(Ctx);
  if (!c) throw new Error("useScan must be used inside <ScanProvider>");
  return c;
};

const FINISH_HOLD_MS = 3200;

export function ScanProvider({ children }: { children: React.ReactNode }) {
  const qc = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [jobId, setJobId] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [starting, setStarting] = useState(false);
  const seen = useRef(new Set<string>());
  const finished = useRef(new Set<string>());
  const dashboard = useDashboard();

  const adopt = useCallback((id: string, show: boolean) => {
    setJobId(id);
    if (show) setOpen(true);
  }, []);

  // /dashboard?scan=<jobId> from the marketing "Launch live demo" flow.
  const scanParam = params.get("scan");
  useEffect(() => {
    if (!scanParam) return;
    seen.current.add(scanParam);
    adopt(scanParam, true);
    const next = new URLSearchParams(params.toString());
    next.delete("scan");
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [scanParam, params, pathname, router, adopt]);

  // Any scan that is already running server-side.
  const last = dashboard.data?.last_scan;
  useEffect(() => {
    if (!last || seen.current.has(last.id)) return;
    if (last.status === "queued" || last.status === "running") {
      seen.current.add(last.id);
      adopt(last.id, true);
    }
  }, [last, adopt]);

  const scan = useScanJob(jobId);
  const job = scan.data;
  const isRunning = !!jobId && (!job || job.status === "queued" || job.status === "running");

  // Refresh data the moment the scan completes so the reveal shows fresh numbers.
  useEffect(() => {
    if (!job || job.status !== "completed" || finished.current.has(job.id)) return;
    finished.current.add(job.id);
    qc.invalidateQueries({ queryKey: qk.dashboard });
    qc.invalidateQueries({ queryKey: ["findings"] });
  }, [job, qc]);

  // Auto-reveal after the finish hold.
  useEffect(() => {
    if (!open || job?.status !== "completed") return;
    const t = setTimeout(() => setOpen(false), FINISH_HOLD_MS);
    return () => clearTimeout(t);
  }, [open, job?.status]);

  useEffect(() => {
    if (scan.isError && open) {
      toast.error("Lost track of the scan", { description: errorMessage(scan.error) });
      setOpen(false);
    }
  }, [scan.isError, scan.error, open]);

  const startScan = useCallback(async () => {
    setStarting(true);
    try {
      const { job_id } = await api.scans.trigger();
      seen.current.add(job_id);
      adopt(job_id, true);
    } catch (e) {
      toast.error("Could not start a scan", { description: errorMessage(e) });
    } finally {
      setStarting(false);
    }
  }, [adopt]);

  const value = useMemo<ScanCtx>(
    () => ({
      job,
      jobId,
      isRunning,
      starting,
      overlayOpen: open,
      startScan,
      openOverlay: () => jobId && setOpen(true),
      closeOverlay: () => setOpen(false),
    }),
    [job, jobId, isRunning, starting, open, startScan],
  );

  return (
    <Ctx.Provider value={value}>
      {children}
      <ScanOverlay />
    </Ctx.Provider>
  );
}
