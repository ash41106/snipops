"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Hourglass, PowerOff, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { GlassPanel, PanelHeader, Pill, blackPill, errorMessage } from "@/components/app/primitives";
import type { Tone } from "@/components/app/primitives/badges";
import { api } from "@/lib/api/client";
import type { FindingDetail, ScreamStage } from "@/lib/api/types";
import { qk, useJob } from "@/lib/queries";

const STAGE: Record<ScreamStage, { label: string; tone: Tone; text: string }> = {
  unavailable: { label: "not available", tone: "neutral", text: "" },
  available: {
    label: "ready to start",
    tone: "info",
    text: "Not sure nobody needs it? Stop it first through a PR, wait, and only then delete it. Reverting the PR starts it again.",
  },
  stopping: { label: "stop PR open", tone: "info", text: "Merge and apply the stop PR to begin the wait." },
  waiting: { label: "waiting", tone: "warn", text: "The instance is stopped. If anyone needs it back, revert the stop PR." },
  awaiting_scan: { label: "wait over", tone: "warn", text: "Run a scan to confirm it is still stopped before deleting." },
  screamed: { label: "someone screamed", tone: "bad", text: "It is running again since the stop. SnipOps will not offer the delete." },
  blocked: {
    label: "delete blocked",
    tone: "bad",
    text: "Nobody screamed, but a safety check now blocks the delete. Resolve it first.",
  },
  ready: { label: "nobody screamed", tone: "good", text: "Stopped for the whole wait and nobody started it. Safe to delete." },
  deleting: { label: "delete PR open", tone: "info", text: "Review and merge the delete PR." },
  finished: { label: "deleted", tone: "good", text: "The scream test is complete." },
};

const WAITS = [7, 14, 30];

export function ScreamCard({ finding, canAct }: { finding: FindingDetail; canAct: boolean }) {
  const qc = useQueryClient();
  const key = ["scream", finding.id] as const;
  const q = useQuery({ queryKey: key, queryFn: () => api.findings.screamStatus(finding.id) });
  const [wait, setWait] = useState(14);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const job = useJob(jobId);
  const handled = useRef<string | null>(null);

  useEffect(() => {
    const j = job.data;
    if (!j || handled.current === j.id) return;
    if (j.status === "completed") {
      handled.current = j.id;
      toast.success("Pull request opened", { description: "Validated, with a rollback script." });
      void qc.invalidateQueries({ queryKey: key });
      void qc.invalidateQueries({ queryKey: qk.finding(finding.id) });
      void qc.invalidateQueries({ queryKey: ["prs"] });
      setJobId(null);
    } else if (j.status === "failed") {
      handled.current = j.id;
      toast.error("Scream test step failed", { description: j.error ?? undefined });
      setJobId(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.data]);

  const run = async (fn: () => Promise<{ job_id: string }>) => {
    setBusy(true);
    try {
      setJobId((await fn()).job_id);
    } catch (e) {
      toast.error("Couldn't start", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  const s = q.data;
  if (!s) return null;
  const meta = STAGE[s.stage];
  // `supported` is a start-time answer; a test already under way keeps its stage and shows guard_warning.
  const unavailable = s.stage === "unavailable" || (!s.supported && !s.stop_pr_id);
  const working = busy || !!jobId;
  const prId = s.finish_pr_id ?? s.stop_pr_id;

  return (
    <GlassPanel>
      <PanelHeader title="Scream test" description="Stop, wait, then delete" actions={<Pill tone={meta.tone}>{meta.label}</Pill>} />
      <div className="space-y-3 px-5 pb-4 pt-3 text-xs">
        {meta.text && <p className="leading-relaxed text-muted-foreground">{meta.text}</p>}
        {s.guard_warning && (
          <p className="rounded-md border border-red-500/30 bg-red-500/10 px-3 py-2 font-medium leading-relaxed">
            {s.guard_warning}
          </p>
        )}
        {unavailable && s.reason && (
          <p className="leading-relaxed text-muted-foreground">
            Scream test unavailable: <span className="font-medium text-foreground">{s.reason}</span>
          </p>
        )}
        {s.ends_at && (s.stage === "waiting" || s.stage === "awaiting_scan") && (
          <p className="flex items-center gap-1.5 font-medium">
            <Hourglass className="size-3.5" /> Wait ends {new Date(s.ends_at).toLocaleDateString()}
          </p>
        )}
        {s.stage === "available" && !unavailable && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-muted-foreground">Wait</span>
            {WAITS.map((d) => (
              <Button key={d} size="sm" variant={wait === d ? "default" : "outline"} className="h-7 rounded-full px-3"
                onClick={() => setWait(d)}>
                {d} days
              </Button>
            ))}
          </div>
        )}
        {s.stage === "available" && !unavailable && (
          <Button className={`${blackPill} w-full`} disabled={!canAct || working}
            onClick={() => run(() => api.findings.screamStart(finding.id, wait))}>
            <PowerOff /> {working ? "Opening stop PR…" : `Start ${wait}-day scream test`}
          </Button>
        )}
        {s.stage === "ready" && !s.guard_warning && (
          <Button className={`${blackPill} w-full`} disabled={!canAct || working}
            onClick={() => run(() => api.findings.screamFinish(finding.id))}>
            <Trash2 /> {working ? "Opening delete PR…" : "Open the delete PR"}
          </Button>
        )}
        {s.demo && canAct && ["waiting", "awaiting_scan", "ready"].includes(s.stage) && (
          <Button variant="outline" size="sm" className="w-full rounded-full" disabled={working}
            onClick={async () => {
              try {
                qc.setQueryData(key, await api.findings.screamDemoScream(finding.id));
              } catch (e) {
                toast.error("Couldn't simulate", { description: errorMessage(e) });
              }
            }}>
            Demo: someone starts it again
          </Button>
        )}
        {prId && (
          <Button asChild variant="outline" size="sm" className="w-full rounded-full">
            <Link href={`/prs/${prId}`}>View {s.finish_pr_id ? "delete" : "stop"} PR</Link>
          </Button>
        )}
      </div>
    </GlassPanel>
  );
}
