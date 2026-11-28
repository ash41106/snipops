"use client";

import { createContext, useCallback, useContext, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2, TriangleAlert } from "lucide-react";
import { api, ApiError } from "@/lib/api/client";

type Status = "idle" | "loading" | "error";
interface DemoCtx {
  status: Status;
  error: string | null;
  launch: () => Promise<void>;
}
const Ctx = createContext<DemoCtx>({ status: "idle", error: null, launch: async () => {} });
export const useDemo = () => useContext(Ctx);

const API_DOWN = "Couldn't reach the SnipOps API. Start the API with run.bat (or scripts/dev.sh), then try again.";

export function DemoProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [status, setStatus] = useState<Status>("idle");
  const [error, setError] = useState<string | null>(null);

  const launch = useCallback(async () => {
    if (status === "loading") return;
    setStatus("loading");
    setError(null);
    try {
      const session = await api.auth.demoSession();
      router.push(session.initial_scan_job_id ? `/dashboard?scan=${encodeURIComponent(session.initial_scan_job_id)}` : "/dashboard");
    } catch (e) {
      setError(
        e instanceof ApiError && e.status < 502 && e.status !== 0
          ? `${e.message} (${e.code}). Start the API with run.bat (or scripts/dev.sh) if it is not running.`
          : API_DOWN,
      );
      setStatus("error");
    }
  }, [status, router]);

  const value = useMemo(() => ({ status, error, launch }), [status, error, launch]);
  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="mk-toast-region" role="status" aria-live="polite">
        {status === "loading" && (
          <div className="mk-toast">
            <Loader2 className="mk-spin" size={16} aria-hidden /> Provisioning your isolated Acme Cloud Corp sandbox…
          </div>
        )}
        {status === "error" && error && (
          <div className="mk-toast mk-toast--err" role="alert">
            <TriangleAlert size={16} aria-hidden /> <span>{error}</span>
            <button onClick={() => setStatus("idle")} className="mk-toast-x" aria-label="Dismiss">×</button>
          </div>
        )}
      </div>
    </Ctx.Provider>
  );
}

export function DemoButton({
  children = "Launch live demo",
  className = "mk-btn mk-btn--ghost",
}: {
  children?: React.ReactNode;
  className?: string;
}) {
  const { status, launch } = useDemo();
  const busy = status === "loading";
  return (
    <button type="button" className={className} onClick={launch} disabled={busy} aria-busy={busy}>
      {busy ? (
        <>
          <Loader2 className="mk-spin" size={16} aria-hidden /> Provisioning…
        </>
      ) : (
        children
      )}
    </button>
  );
}
