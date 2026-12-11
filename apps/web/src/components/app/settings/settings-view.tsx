"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Bell, Building2, History, Loader2, Lock, Plus, RotateCcw, Save, ShieldCheck, Tag, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  EmptyState,
  ErrorState,
  GlassPanel,
  PageHeader,
  PanelHeader,
  Pager,
  Pill,
  TableSkeleton,
  blackPill,
  errorMessage,
} from "@/components/app/primitives";
import { ApiTokensPanel } from "@/components/app/settings/api-tokens";
import { api } from "@/lib/api/client";
import type { FindingType, Policy, PolicyUpdate } from "@/lib/api/types";
import { FINDING_LABEL, dateTime, relTime, usd } from "@/lib/format";
import { qk, useAuditLogs, useCloudAccounts, useGitConnections, useMe, usePolicy } from "@/lib/queries";
import { cn } from "@/lib/utils";

const TABS = [
  { value: "policies", label: "Policies", icon: ShieldCheck },
  { value: "notifications", label: "Notifications", icon: Bell },
  { value: "audit", label: "Audit log", icon: History },
  { value: "org", label: "Organization", icon: Building2 },
] as const;
type TabValue = (typeof TABS)[number]["value"];

type Draft = Omit<PolicyUpdate, "slack_webhook_url" | "clear_slack_webhook">;

const toDraft = (p: Policy): Draft => ({
  min_monthly_savings_usd: p.min_monthly_savings_usd,
  min_safety_score_auto_pr: p.min_safety_score_auto_pr,
  min_safety_score_manual_pr: p.min_safety_score_manual_pr,
  auto_pr_enabled_types: [...p.auto_pr_enabled_types].sort(),
  protected_tags: { ...p.protected_tags },
  prod_requires_manual_approval: p.prod_requires_manual_approval,
});

const same = (a: Draft, b: Draft) => JSON.stringify(a) === JSON.stringify(b);

function AdminNotice() {
  return (
    <p className="flex items-center gap-2 rounded-lg bg-foreground/[0.04] px-3 py-2 text-xs text-muted-foreground">
      <Lock className="size-3.5" /> Read-only. Only organization admins can change policies.
    </p>
  );
}

function SliderRow({
  id,
  label,
  description,
  value,
  min,
  max,
  step,
  format,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  description: string;
  value: number;
  min: number;
  max: number;
  step: number;
  format: (n: number) => string;
  onChange: (n: number) => void;
  disabled: boolean;
}) {
  return (
    <div className="grid gap-3 py-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,18rem)] sm:items-center">
      <div>
        <Label htmlFor={id} className="text-sm font-medium">
          {label}
        </Label>
        <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>
      </div>
      <div className="flex items-center gap-3">
        <Slider id={id} value={[value]} min={min} max={max} step={step} onValueChange={(v) => onChange(v[0])} disabled={disabled} aria-label={label} className="flex-1" />
        <span className="w-16 text-right font-mono text-sm tabular-nums">{format(value)}</span>
      </div>
    </div>
  );
}

function ProtectedTags({ tags, onChange, disabled }: { tags: Record<string, string>; onChange: (t: Record<string, string>) => void; disabled: boolean }) {
  const [k, setK] = useState("");
  const [v, setV] = useState("");
  const add = () => {
    const key = k.trim();
    if (!key) return;
    onChange({ ...tags, [key]: v.trim() || "*" });
    setK("");
    setV("");
  };
  const entries = Object.entries(tags);
  return (
    <div className="space-y-3 py-4">
      <div>
        <p className="text-sm font-medium">Protected tags</p>
        <p className="mt-0.5 text-xs text-muted-foreground">
          Resources carrying any of these tags are never remediated. Use <span className="font-mono">*</span> to match any value.
        </p>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {entries.length === 0 && <span className="text-xs text-muted-foreground">No protected tags.</span>}
        {entries.map(([key, val]) => (
          <span key={key} className="inline-flex h-7 items-center gap-1 rounded-full bg-lilac/20 pl-3 pr-1 font-mono text-[11px] ring-1 ring-inset ring-lilac/40">
            <Tag className="size-3 opacity-60" />
            {key}
            <span className="text-muted-foreground">=</span>
            {val}
            {!disabled && (
              <button
                type="button"
                aria-label={`Remove protected tag ${key}`}
                onClick={() => {
                  const next = { ...tags };
                  delete next[key];
                  onChange(next);
                }}
                className="ml-0.5 grid size-5 place-items-center rounded-full hover:bg-foreground/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <X className="size-3" />
              </button>
            )}
          </span>
        ))}
      </div>
      {!disabled && (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            add();
          }}
        >
          <Input value={k} onChange={(e) => setK(e.target.value)} placeholder="tag key, e.g. snipops:keep" aria-label="Tag key" className="h-8 w-52 font-mono text-xs" maxLength={128} />
          <Input value={v} onChange={(e) => setV(e.target.value)} placeholder="value or *" aria-label="Tag value" className="h-8 w-36 font-mono text-xs" maxLength={256} />
          <Button type="submit" variant="outline" size="sm" className="h-8 rounded-full" disabled={!k.trim()}>
            <Plus /> Add tag
          </Button>
        </form>
      )}
    </div>
  );
}

function PoliciesTab({ policy, isAdmin }: { policy: Policy; isAdmin: boolean }) {
  const qc = useQueryClient();
  const base = useMemo(() => toDraft(policy), [policy]);
  const [draft, setDraft] = useState<Draft>(base);
  const [busy, setBusy] = useState(false);
  useEffect(() => setDraft(base), [base]);
  const dirty = !same(draft, base);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setDraft((d) => ({ ...d, [k]: v }));
  const invalid = draft.min_safety_score_manual_pr > draft.min_safety_score_auto_pr;

  const save = async () => {
    setBusy(true);
    try {
      const updated = await api.policies.update(draft);
      qc.setQueryData(qk.policy, updated);
      void qc.invalidateQueries({ queryKey: ["audit"] });
      toast.success("Policies saved", { description: "Applies from the next scan." });
    } catch (e) {
      toast.error("Couldn't save policies", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  const types = Object.keys(FINDING_LABEL) as FindingType[];
  const enabled = new Set(draft.auto_pr_enabled_types as string[]);

  return (
    <div className="space-y-4 pb-20">
      {!isAdmin && <AdminNotice />}
      <GlassPanel>
        <PanelHeader title="Safety gates" description="Thresholds the deterministic safety score must clear before SnipOps opens a pull request" />
        <div className="divide-y px-5 pb-1">
          <SliderRow
            id="min-savings"
            label="Minimum monthly savings"
            description="Findings below this are recorded as ignored by policy."
            value={draft.min_monthly_savings_usd}
            min={0}
            max={500}
            step={5}
            format={(n) => usd(n, { whole: true })}
            onChange={(n) => set("min_monthly_savings_usd", n)}
            disabled={!isAdmin}
          />
          <SliderRow
            id="auto-pr"
            label="Auto-PR safety threshold"
            description="After each scan, enabled finding types at or above this score open pull requests automatically (not in the demo sandbox)."
            value={draft.min_safety_score_auto_pr}
            min={0.5}
            max={1}
            step={0.01}
            format={(n) => n.toFixed(2)}
            onChange={(n) => set("min_safety_score_auto_pr", n)}
            disabled={!isAdmin}
          />
          <SliderRow
            id="manual-pr"
            label="Manual-PR safety threshold"
            description="Below this score, opening a PR requires an audited override."
            value={draft.min_safety_score_manual_pr}
            min={0.3}
            max={1}
            step={0.01}
            format={(n) => n.toFixed(2)}
            onChange={(n) => set("min_safety_score_manual_pr", n)}
            disabled={!isAdmin}
          />
          {invalid && <p className="py-2 text-xs text-danger">The manual-PR threshold can&apos;t be higher than the auto-PR threshold.</p>}
          <div className="flex items-center justify-between gap-4 py-4">
            <div>
              <Label htmlFor="prod-approval" className="text-sm font-medium">
                Production needs manual approval
              </Label>
              <p className="mt-0.5 text-xs text-muted-foreground">Never auto-open pull requests for resources tagged as prod.</p>
            </div>
            <Switch
              id="prod-approval"
              checked={draft.prod_requires_manual_approval}
              onCheckedChange={(c) => set("prod_requires_manual_approval", c)}
              disabled={!isAdmin}
            />
          </div>
          <ProtectedTags tags={draft.protected_tags} onChange={(t) => set("protected_tags", t)} disabled={!isAdmin} />
        </div>
      </GlassPanel>

      <GlassPanel>
        <PanelHeader
          title="Auto-PR finding types"
          description="Finding types SnipOps may open pull requests for without a click, once they clear the auto-PR threshold"
          actions={<Pill mono>{enabled.size}/{types.length}</Pill>}
        />
        <ul className="grid gap-x-6 px-5 pb-3 pt-2 sm:grid-cols-2">
          {types.map((t) => (
            <li key={t} className="flex items-center justify-between gap-3 border-b border-dashed py-2.5">
              <Label htmlFor={`type-${t}`} className="text-[13px] font-normal">
                {FINDING_LABEL[t]}
              </Label>
              <Switch
                id={`type-${t}`}
                checked={enabled.has(t)}
                disabled={!isAdmin}
                onCheckedChange={(c) => {
                  const next = new Set(enabled);
                  if (c) next.add(t);
                  else next.delete(t);
                  set("auto_pr_enabled_types", [...next].sort());
                }}
              />
            </li>
          ))}
        </ul>
      </GlassPanel>

      <p className="text-xs text-muted-foreground">Last changed {policy.updated_at ? relTime(policy.updated_at) : "never"}.</p>

      {isAdmin && dirty && (
        <div className="sticky bottom-4 z-10 flex justify-end">
          <div className="glass glass-strong flex items-center gap-2 rounded-full p-1.5 pl-4 shadow-lg">
            <span className="text-xs text-muted-foreground">Unsaved changes</span>
            <Button variant="ghost" size="sm" className="rounded-full" onClick={() => setDraft(base)} disabled={busy}>
              <RotateCcw /> Discard
            </Button>
            <Button size="sm" className={blackPill} onClick={save} disabled={busy || invalid}>
              {busy ? <Loader2 className="animate-spin" /> : <Save />} Save policies
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function NotificationsTab({ policy, isAdmin }: { policy: Policy; isAdmin: boolean }) {
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = /^https:\/\/\S+$/.test(url.trim());

  const put = async (patch: Pick<PolicyUpdate, "slack_webhook_url" | "clear_slack_webhook">, ok: string) => {
    setBusy(true);
    try {
      const updated = await api.policies.update({ ...toDraft(policy), ...patch });
      qc.setQueryData(qk.policy, updated);
      void qc.invalidateQueries({ queryKey: ["audit"] });
      setUrl("");
      toast.success(ok);
    } catch (e) {
      toast.error("Couldn't update Slack", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <GlassPanel>
      <PanelHeader
        title="Slack"
        description="Post a message when a pull request opens and when savings are verified."
        actions={<Pill tone={policy.slack_webhook_configured ? "good" : "neutral"}>{policy.slack_webhook_configured ? "connected" : "not connected"}</Pill>}
      />
      <form
        className="space-y-3 px-5 pb-5 pt-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) void put({ slack_webhook_url: url.trim() }, "Slack webhook saved");
        }}
      >
        {!isAdmin && <AdminNotice />}
        <div className="space-y-1.5">
          <Label htmlFor="slack-url">{policy.slack_webhook_configured ? "Replace incoming webhook URL" : "Incoming webhook URL"}</Label>
          <Input
            id="slack-url"
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://hooks.slack.com/services/…"
            className="font-mono text-xs"
            disabled={!isAdmin || busy}
            autoComplete="off"
            aria-invalid={url.length > 0 && !valid}
          />
          <p className="text-[11px] text-muted-foreground">Stored encrypted and never shown again after saving.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" className={blackPill} disabled={!isAdmin || busy || !valid}>
            {busy ? <Loader2 className="animate-spin" /> : <Save />} Save webhook
          </Button>
          {policy.slack_webhook_configured && (
            <Button
              type="button"
              variant="outline"
              className="rounded-full"
              disabled={!isAdmin || busy}
              onClick={() => void put({ slack_webhook_url: null, clear_slack_webhook: true }, "Slack disconnected")}
            >
              Disconnect Slack
            </Button>
          )}
        </div>
      </form>
    </GlassPanel>
  );
}

const AUDIT_PAGE = 30;

function AuditTab() {
  const [offset, setOffset] = useState(0);
  const [actionInput, setActionInput] = useState("");
  const [action, setAction] = useState("");
  useEffect(() => {
    const t = setTimeout(() => {
      setAction(actionInput.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(t);
  }, [actionInput]);
  const q = useAuditLogs({ limit: AUDIT_PAGE, offset, action: action || undefined });
  const items = q.data?.items ?? [];

  return (
    <GlassPanel className="overflow-hidden">
      <PanelHeader
        title="Audit log"
        description="Every scan, pull request, override, policy change and export"
        actions={
          <Input
            value={actionInput}
            onChange={(e) => setActionInput(e.target.value)}
            placeholder="Filter by action"
            aria-label="Filter audit log by action"
            className="h-8 w-44 rounded-full font-mono text-xs"
          />
        }
      />
      <div className="mt-3 border-t">
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load the audit log" />
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className={cn("w-full min-w-[760px] text-sm", q.isFetching && !q.isPending && "opacity-70")}>
              <thead>
                <tr className="border-b text-left text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
                  <th className="px-3 py-2.5 pl-5">When</th>
                  <th className="px-3 py-2.5">Actor</th>
                  <th className="px-3 py-2.5">Action</th>
                  <th className="px-3 py-2.5 pr-5">Details</th>
                </tr>
              </thead>
              <tbody>
                {q.isPending ? (
                  <TableSkeleton cols={4} rows={8} />
                ) : items.length === 0 ? (
                  <tr>
                    <td colSpan={4}>
                      <EmptyState title={action ? "No events match this action" : "No audit events yet"} description={action ? "Try a shorter filter, e.g. pr or policy." : undefined} />
                    </td>
                  </tr>
                ) : (
                  items.map((l) => {
                    const meta = Object.entries(l.metadata ?? {}).filter(([, v]) => v !== null && v !== undefined);
                    return (
                      <tr key={l.id} className="border-b align-top last:border-0 hover:bg-foreground/[0.03]">
                        <td className="whitespace-nowrap px-3 py-2.5 pl-5 text-xs text-muted-foreground" title={dateTime(l.created_at)}>
                          {relTime(l.created_at)}
                        </td>
                        <td className="max-w-52 px-3 py-2.5">
                          <p className="truncate text-xs">{l.actor_email ?? (l.actor_type === "webhook" ? "GitHub webhook" : "SnipOps worker")}</p>
                          <p className="text-[11px] text-muted-foreground">{l.actor_type.replace(/_/g, " ")}</p>
                        </td>
                        <td className="px-3 py-2.5">
                          <Pill tone={/override|dismiss|delete|fail/.test(l.action) ? "warn" : /merge|verif/.test(l.action) ? "good" : "neutral"} mono>
                            {l.action}
                          </Pill>
                        </td>
                        <td className="max-w-[28rem] px-3 py-2.5 pr-5">
                          <div className="flex flex-wrap gap-1">
                            {l.target_id && <span className="rounded-md bg-foreground/5 px-1.5 py-0.5 font-mono text-[11px]">{l.target_id.slice(0, 12)}</span>}
                            {meta.slice(0, 4).map(([k, v]) => (
                              <span key={k} className="max-w-64 truncate rounded-md bg-foreground/5 px-1.5 py-0.5 font-mono text-[11px]" title={typeof v === "object" ? JSON.stringify(v) : String(v)}>
                                <span className="mr-1 text-muted-foreground">{k}</span>
                                {typeof v === "object" ? JSON.stringify(v) : String(v)}
                              </span>
                            ))}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <Pager offset={offset} limit={AUDIT_PAGE} total={q.data?.total ?? 0} onChange={setOffset} />
    </GlassPanel>
  );
}

function PasswordPanel() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const tooShort = next.length > 0 && next.length < 10;
  const mismatch = confirm.length > 0 && confirm !== next;
  const ready = current.length > 0 && next.length >= 10 && confirm === next;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    try {
      await api.auth.changePassword(current, next);
      setCurrent("");
      setNext("");
      setConfirm("");
      toast.success("Password changed", { description: "Your other sessions have been signed out." });
    } catch (err) {
      toast.error("Couldn't change the password", { description: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  const fields = [
    { id: "pw-current", label: "Current password", value: current, set: setCurrent, auto: "current-password", invalid: false },
    { id: "pw-new", label: "New password", value: next, set: setNext, auto: "new-password", invalid: tooShort },
    { id: "pw-confirm", label: "Repeat new password", value: confirm, set: setConfirm, auto: "new-password", invalid: mismatch },
  ];

  return (
    <GlassPanel>
      <PanelHeader title="Password" description="Changing it signs out your other sessions." />
      <form className="space-y-3 px-5 pb-5 pt-3" onSubmit={submit}>
        {fields.map((f) => (
          <div key={f.id} className="space-y-1.5">
            <Label htmlFor={f.id}>{f.label}</Label>
            <Input
              id={f.id}
              type="password"
              value={f.value}
              onChange={(e) => f.set(e.target.value)}
              autoComplete={f.auto}
              maxLength={256}
              aria-invalid={f.invalid}
              disabled={busy}
            />
          </div>
        ))}
        <p className="text-[11px] text-muted-foreground" aria-live="polite">
          {mismatch ? "The new passwords don't match." : "At least 10 characters."}
        </p>
        <Button type="submit" className={blackPill} disabled={!ready || busy}>
          {busy ? <Loader2 className="animate-spin" /> : <Lock />} Change password
        </Button>
      </form>
    </GlassPanel>
  );
}

function OrgTab() {
  const me = useMe();
  const accounts = useCloudAccounts();
  const conns = useGitConnections();
  const org = me.data?.org;
  const user = me.data?.user;
  if (!org || !user) return <Skeleton className="h-60 rounded-2xl" />;
  const rows: [string, React.ReactNode][] = [
    ["Name", org.name],
    ["Slug", <span key="s" className="font-mono">{org.slug}</span>],
    ["Plan", <span key="p" className="capitalize">{org.billing_plan.replace(/_/g, " ")}</span>],
    ["Savings share", `${org.savings_share_pct}% of verified savings`],
    ["Mode", org.is_demo_mode ? <Pill key="m" tone="coral">Demo sandbox</Pill> : <Pill key="m" tone="good">Live</Pill>],
  ];
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <GlassPanel>
        <PanelHeader title="Organization" />
        <dl className="px-5 pb-4 pt-2 text-sm">
          {rows.map(([k, v]) => (
            <div key={k} className="flex items-center justify-between gap-4 border-b border-dashed py-2.5 last:border-0">
              <dt className="text-xs text-muted-foreground">{k}</dt>
              <dd className="text-right">{v}</dd>
            </div>
          ))}
        </dl>
      </GlassPanel>
      <div className="space-y-4">
        <GlassPanel>
          <PanelHeader title="You" />
          <div className="flex items-center gap-3 px-5 pb-4 pt-3">
            <span className="accent-gradient grid size-10 place-items-center rounded-full text-sm font-semibold text-white">
              {user.full_name
                .split(" ")
                .map((p) => p[0])
                .slice(0, 2)
                .join("")
                .toUpperCase()}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{user.full_name}</p>
              <p className="truncate text-xs text-muted-foreground">{user.email}</p>
            </div>
            <Pill tone={user.role === "admin" ? "coral" : user.role === "engineer" ? "lilac" : "neutral"}>{user.role}</Pill>
          </div>
        </GlassPanel>
        {!org.is_demo_mode && <PasswordPanel />}
        <ApiTokensPanel canEngineer={user.role !== "viewer"} />
        <GlassPanel>
          <PanelHeader
            title="Connections"
            actions={
              <Button asChild variant="outline" size="sm" className="rounded-full">
                <Link href="/onboarding">Manage</Link>
              </Button>
            }
          />
          <ul className="space-y-2 px-5 pb-4 pt-3 text-sm">
            <li className="flex justify-between">
              <span className="text-muted-foreground">AWS accounts</span>
              <span className="font-mono tabular-nums">{accounts.data?.total ?? "—"}</span>
            </li>
            <li className="flex justify-between">
              <span className="text-muted-foreground">Git repositories</span>
              <span className="font-mono tabular-nums">{conns.data?.total ?? "—"}</span>
            </li>
          </ul>
        </GlassPanel>
      </div>
    </div>
  );
}

export function SettingsView() {
  const me = useMe();
  const policy = usePolicy();
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const t = sp.get("tab");
  const tab: TabValue = TABS.some((x) => x.value === t) ? (t as TabValue) : "policies";
  const isAdmin = me.data?.user.role === "admin";

  const setTab = (v: string) => {
    const next = new URLSearchParams(sp.toString());
    if (v === "policies") next.delete("tab");
    else next.set("tab", v);
    const qs = next.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  };

  const needsPolicy = (body: (p: Policy) => React.ReactNode) =>
    policy.isPending ? (
      <div className="space-y-4">
        <Skeleton className="h-72 rounded-2xl" />
        <Skeleton className="h-48 rounded-2xl" />
      </div>
    ) : policy.isError ? (
      <GlassPanel>
        <ErrorState error={policy.error} onRetry={() => void policy.refetch()} title="Couldn't load policies" />
      </GlassPanel>
    ) : (
      body(policy.data)
    );

  return (
    <div className="mx-auto w-full max-w-[1100px] space-y-5 px-4 py-6 sm:px-6">
      <PageHeader eyebrow="Guardrails & governance" title="Settings" />
      <Tabs value={tab} onValueChange={setTab} className="gap-4">
        <div className="scroll-thin -mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
          <TabsList className="rounded-full bg-foreground/[0.05] p-1">
            {TABS.map(({ value, label, icon: Icon }) => (
              <TabsTrigger key={value} value={value} className="rounded-full px-3.5 text-xs">
                <Icon className="size-3.5" /> {label}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <TabsContent value="policies">{needsPolicy((p) => <PoliciesTab policy={p} isAdmin={isAdmin} />)}</TabsContent>
        <TabsContent value="notifications">{needsPolicy((p) => <NotificationsTab policy={p} isAdmin={isAdmin} />)}</TabsContent>
        <TabsContent value="audit">
          <AuditTab />
        </TabsContent>
        <TabsContent value="org">
          <OrgTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
