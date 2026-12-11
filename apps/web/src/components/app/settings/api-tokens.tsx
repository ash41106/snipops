"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Copy, KeyRound, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { GlassPanel, PanelHeader, Pill, errorMessage } from "@/components/app/primitives";
import { api } from "@/lib/api/client";

const KEY = ["api-tokens"] as const;

/** Long-lived tokens for the cost-gate GitHub Action and the MCP server. */
export function ApiTokensPanel({ canEngineer }: { canEngineer: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEY, queryFn: api.auth.apiTokens });
  const [name, setName] = useState("");
  const [role, setRole] = useState<"viewer" | "engineer">("viewer");
  const [secret, setSecret] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const create = async () => {
    setBusy(true);
    try {
      const out = await api.auth.createApiToken({ name: name.trim(), days: 90, role });
      setSecret(out.token);
      setName("");
      void qc.invalidateQueries({ queryKey: KEY });
    } catch (e) {
      toast.error("Couldn't create the token", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (id: string) => {
    try {
      await api.auth.revokeApiToken(id);
      void qc.invalidateQueries({ queryKey: KEY });
      toast.success("Token revoked");
    } catch (e) {
      toast.error("Couldn't revoke", { description: errorMessage(e) });
    }
  };

  const live = (q.data?.items ?? []).filter((t) => !t.revoked).reverse();

  return (
    <GlassPanel>
      <PanelHeader title="API tokens" description="For the cost-gate GitHub Action and the MCP server. Valid 90 days." />
      <div className="space-y-3 px-5 pb-4 pt-3 text-xs">
        <p className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 leading-relaxed text-muted-foreground">
          Tokens are not ended by &quot;sign out everywhere&quot; or a password change. A token stops working only
          when you revoke it here or when it expires.
        </p>
        <div className="flex flex-wrap gap-2">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. ci cost gate" className="h-8 min-w-0 flex-1" maxLength={80} />
          <Button size="sm" variant={role === "viewer" ? "default" : "outline"} className="h-8 rounded-full" onClick={() => setRole("viewer")}>
            read-only
          </Button>
          {canEngineer && (
            <Button size="sm" variant={role === "engineer" ? "default" : "outline"} className="h-8 rounded-full" onClick={() => setRole("engineer")}>
              can open PRs
            </Button>
          )}
          <Button size="sm" className="h-8 rounded-full" disabled={!name.trim() || busy} onClick={create}>
            <KeyRound /> Create
          </Button>
        </div>
        {secret && (
          <div className="space-y-1.5 rounded-xl border border-dashed p-3">
            <p className="font-medium">Copy it now: it is shown only once.</p>
            <div className="flex items-center gap-2">
              <code className="min-w-0 flex-1 truncate font-mono">{secret}</code>
              <Button size="sm" variant="outline" className="h-7 rounded-full"
                onClick={() => { void navigator.clipboard.writeText(secret); toast.success("Copied"); }}>
                <Copy /> Copy
              </Button>
            </div>
          </div>
        )}
        <ul className="space-y-1.5">
          {live.length === 0 && <li className="text-muted-foreground">No active tokens.</li>}
          {live.map((t) => (
            <li key={t.id} className="flex items-center justify-between gap-2">
              <span className="min-w-0 truncate">{t.name}</span>
              <span className="flex items-center gap-2">
                <Pill tone={t.role === "engineer" ? "lilac" : "neutral"}>{t.role}</Pill>
                <span className="text-muted-foreground">until {new Date(t.expires_at).toLocaleDateString()}</span>
                <Button size="icon" variant="ghost" className="size-7" title="Revoke" onClick={() => revoke(t.id)}>
                  <Trash2 />
                </Button>
              </span>
            </li>
          ))}
        </ul>
      </div>
    </GlassPanel>
  );
}
