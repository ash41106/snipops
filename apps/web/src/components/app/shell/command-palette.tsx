"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { useTheme } from "next-themes";
import { Cloud, FileSpreadsheet, GitPullRequest, History, Moon, Radar, RotateCcw, ShieldCheck, Sun } from "lucide-react";
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
  CommandShortcut,
} from "@/components/ui/command";
import { api } from "@/lib/api/client";
import { FINDING_LABEL, usd } from "@/lib/format";
import { useMe } from "@/lib/queries";
import { useScan } from "@/components/app/scan/scan-provider";
import { NAV } from "./nav";

export function CommandPalette({
  open,
  onOpenChange,
  onReset,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onReset: () => void;
}) {
  const router = useRouter();
  const { resolvedTheme, setTheme } = useTheme();
  const { startScan } = useScan();
  const me = useMe();
  const [q, setQ] = useState("");
  const [dq, setDq] = useState("");

  useEffect(() => {
    const t = setTimeout(() => setDq(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => {
    if (!open) setQ("");
  }, [open]);

  const findings = useQuery({
    queryKey: ["palette-findings", dq],
    queryFn: () => api.findings.list({ q: dq || undefined, sort: "savings", order: "desc", limit: 7 }),
    enabled: open,
    staleTime: 30_000,
  });

  const prs = useQuery({
    queryKey: ["palette-prs"],
    queryFn: () => api.prs.list({ state: "open,simulated_open", limit: 5 }),
    enabled: open,
    staleTime: 30_000,
  });

  const run = (fn: () => void) => () => {
    onOpenChange(false);
    fn();
  };

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange} title="Command palette" description="Navigate, jump to a finding, or run an action">
      <CommandInput placeholder="Type a command or search findings…" value={q} onValueChange={setQ} />
      <CommandList className="max-h-[360px]">
        <CommandEmpty>No matches.</CommandEmpty>
        <CommandGroup heading="Navigate">
          {NAV.map(({ href, label, icon: Icon, keys }) => (
            <CommandItem key={href} value={`go ${label}`} onSelect={run(() => router.push(href))}>
              <Icon /> {label}
              <CommandShortcut>{keys}</CommandShortcut>
            </CommandItem>
          ))}
        </CommandGroup>
        <CommandSeparator />
        <CommandGroup heading="Actions">
          <CommandItem value="trigger scan run" onSelect={run(() => void startScan())}>
            <Radar /> Trigger a new scan
          </CommandItem>
          <CommandItem value="toggle theme dark light" onSelect={run(() => setTheme(resolvedTheme === "dark" ? "light" : "dark"))}>
            {resolvedTheme === "dark" ? <Sun /> : <Moon />} Toggle theme
          </CommandItem>
          <CommandItem value="edit safety policies thresholds protected tags" onSelect={run(() => router.push("/settings"))}>
            <ShieldCheck /> Edit safety policies
          </CommandItem>
          <CommandItem value="audit log history" onSelect={run(() => router.push("/settings?tab=audit"))}>
            <History /> View audit log
          </CommandItem>
          <CommandItem value="connect aws account onboarding role" onSelect={run(() => router.push("/onboarding?step=aws"))}>
            <Cloud /> Connect an AWS account
          </CommandItem>
          <CommandItem value="export savings ledger csv download" onSelect={run(() => window.location.assign(api.ledger.exportUrl("csv")))}>
            <FileSpreadsheet /> Export savings ledger (CSV)
          </CommandItem>
          {me.data?.org.is_demo_mode && (
            <CommandItem value="reset demo data" onSelect={run(onReset)}>
              <RotateCcw /> Reset demo data
            </CommandItem>
          )}
        </CommandGroup>
        {(prs.data?.items.length ?? 0) > 0 && (
          <>
            <CommandSeparator />
            <CommandGroup heading="Open pull requests">
              {prs.data!.items.map((p) => (
                <CommandItem key={p.id} value={`pr ${p.pr_number ?? ""} ${p.title} ${p.resource_name ?? p.resource_id}`} onSelect={run(() => router.push(`/prs/${p.id}`))}>
                  <GitPullRequest />
                  <span className="truncate text-xs">{p.title}</span>
                  <CommandShortcut>{usd(p.monthly_savings_usd, { whole: true })}/mo</CommandShortcut>
                </CommandItem>
              ))}
            </CommandGroup>
          </>
        )}
        {(findings.data?.items.length ?? 0) > 0 && (
          <>
            <CommandSeparator />
            <CommandGroup heading={dq ? "Findings" : "Top findings by savings"}>
              {findings.data!.items.map((f) => (
                // value includes the typed query so cmdk's own filter never hides server-matched rows
                <CommandItem key={f.id} value={`finding ${dq} ${f.id}`} onSelect={run(() => router.push(`/findings/${f.id}`))}>
                  <span className="font-mono text-xs">{f.resource.name ?? f.resource.resource_id}</span>
                  <span className="truncate text-xs text-muted-foreground">{FINDING_LABEL[f.finding_type]}</span>
                  <CommandShortcut>{usd(f.monthly_savings_usd, { whole: true })}/mo</CommandShortcut>
                </CommandItem>
              ))}
            </CommandGroup>
          </>
        )}
      </CommandList>
    </CommandDialog>
  );
}
