"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import { FlaskConical, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { JobProgress, errorMessage } from "@/components/app/primitives";
import { api } from "@/lib/api/client";
import { useJob } from "@/lib/queries";

export function ResetDemoDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const job = useJob(jobId);
  const handled = useRef<string | null>(null);

  useEffect(() => {
    if (!open) {
      setJobId(null);
      handled.current = null;
    }
  }, [open]);

  useEffect(() => {
    const j = job.data;
    if (!j || handled.current === j.id) return;
    if (j.status === "completed") {
      handled.current = j.id;
      void qc.invalidateQueries();
      toast.success("Demo data reset", { description: "Fresh 90-day Acme Cloud Corp dataset is loaded." });
      setTimeout(() => onOpenChange(false), 900);
    } else if (j.status === "failed") {
      handled.current = j.id;
      toast.error("Demo reset failed", { description: j.error ?? undefined });
    }
  }, [job.data, qc, onOpenChange]);

  const start = async () => {
    setBusy(true);
    try {
      const { job_id } = await api.demo.reset();
      setJobId(job_id);
    } catch (e) {
      toast.error("Could not reset demo data", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  const running = !!jobId && job.data?.status !== "completed" && job.data?.status !== "failed";

  return (
    <Dialog open={open} onOpenChange={(o) => !running && onOpenChange(o)}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Reset demo data</DialogTitle>
          <DialogDescription>
            Re-seeds the Acme Cloud Corp sandbox: findings, pull requests and ledger entries return to their initial state.
          </DialogDescription>
        </DialogHeader>
        {jobId && <JobProgress job={job.data} pendingLabel="Starting reset…" />}
        <DialogFooter>
          {!jobId ? (
            <>
              <Button variant="ghost" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button onClick={start} disabled={busy}>
                <RotateCcw /> Reset demo data
              </Button>
            </>
          ) : (
            <Button variant="outline" disabled={running} onClick={() => onOpenChange(false)}>
              {running ? "Resetting…" : "Close"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function DemoBanner({ onReset }: { onReset: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-coral/25 bg-[linear-gradient(90deg,color-mix(in_oklab,var(--peach)_40%,transparent),color-mix(in_oklab,var(--coral)_16%,transparent),color-mix(in_oklab,var(--lilac)_22%,transparent))] px-4 py-2 text-xs">
      <FlaskConical className="size-3.5 shrink-0 text-coral" />
      <p className="min-w-0 flex-1 basis-80 font-medium text-foreground/90">
        Interactive Sandbox Mode — Running live ML, Go HCL Patching &amp; Blast-Radius Engine on Acme Cloud Corp (90-day dataset)
      </p>
      <div className="flex max-w-full flex-wrap gap-2">
        <Button asChild size="sm" className="rounded-full bg-[#221b1a] px-3 text-[#fbf6f1] hover:bg-[#221b1a]/85 dark:bg-[#f5ece6] dark:text-[#15110f]">
          <Link href="/onboarding">Connect Your Real AWS Account</Link>
        </Button>
        <Button size="sm" variant="outline" className="rounded-full bg-background/60 px-3" onClick={onReset}>
          <RotateCcw /> Reset Demo Data
        </Button>
      </div>
    </div>
  );
}
