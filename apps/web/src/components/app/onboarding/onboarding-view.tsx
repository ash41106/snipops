"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check, Cloud, ExternalLink, FlaskConical, FolderGit2, Loader2, Lock, Pencil, Radar, ShieldCheck, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  CodeBlock,
  ErrorState,
  GlassPanel,
  JobProgress,
  PageHeader,
  PanelHeader,
  Pill,
  blackPill,
  errorMessage,
} from "@/components/app/primitives";
import { useScan } from "@/components/app/scan/scan-provider";
import { api } from "@/lib/api/client";
import type { CloudAccount, GithubCallbackResult } from "@/lib/api/types";
import { relTime } from "@/lib/format";
import { qk, useAwsTemplate, useCloudAccounts, useDashboard, useGitConnections, useMe } from "@/lib/queries";
import { cn } from "@/lib/utils";

const GITHUB_APP_SLUG = process.env.NEXT_PUBLIC_GITHUB_APP_SLUG ?? "";
const ROLE_ARN_RE = /^arn:aws(-[a-z]+)*:iam::\d{12}:role\/[\w+=,.@\/-]{1,512}$/;
const COMMON_REGIONS = ["us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "eu-north-1", "ap-southeast-1", "ap-south-1"];

type StepKey = "aws" | "github" | "scan";

function StepRail({
  steps,
  active,
  onSelect,
}: {
  steps: { key: StepKey; title: string; hint: string; done: boolean }[];
  active: StepKey;
  onSelect: (k: StepKey) => void;
}) {
  return (
    <ol className="flex gap-2 overflow-x-auto pb-1 lg:flex-col lg:gap-1 lg:overflow-visible lg:pb-0" aria-label="Setup steps">
      {steps.map((s, i) => {
        const current = s.key === active;
        return (
          <li key={s.key} className="relative min-w-52 flex-1 lg:min-w-0">
            {i < steps.length - 1 && <span aria-hidden className="absolute left-[23px] top-12 hidden h-[calc(100%-2.5rem)] w-px bg-border lg:block" />}
            <button
              onClick={() => onSelect(s.key)}
              aria-current={current ? "step" : undefined}
              className={cn(
                "flex w-full items-start gap-3 rounded-xl px-2.5 py-2.5 text-left outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                current ? "bg-card/80 shadow-sm ring-1 ring-border" : "hover:bg-foreground/[0.03]",
              )}
            >
              <span
                className={cn(
                  "relative z-10 grid size-7 shrink-0 place-items-center rounded-full font-mono text-xs ring-1 ring-inset transition-colors",
                  s.done ? "bg-success/15 text-success ring-success/30" : current ? "accent-gradient text-white ring-transparent" : "bg-muted text-muted-foreground ring-border",
                )}
              >
                {s.done ? <Check className="size-3.5" /> : i + 1}
              </span>
              <span className="min-w-0">
                <span className={cn("block text-sm", current ? "font-semibold" : "font-medium")}>{s.title}</span>
                <span className="block text-xs text-muted-foreground">{s.hint}</span>
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function AdminNotice() {
  return (
    <p className="flex items-center gap-2 rounded-lg bg-foreground/[0.04] px-3 py-2 text-xs text-muted-foreground">
      <Lock className="size-3.5" /> Only organization admins can add connections. Ask an admin to finish this step.
    </p>
  );
}

function AccountRow({ a, canRemove }: { a: CloudAccount; canRemove: boolean }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const remove = async () => {
    if (!window.confirm(`Disconnect ${a.display_name}? Existing findings are kept.`)) return;
    setBusy(true);
    try {
      await api.cloudAccounts.remove(a.id);
      void qc.invalidateQueries({ queryKey: qk.cloudAccounts });
      toast.success("Account disconnected");
    } catch (e) {
      toast.error("Couldn't disconnect the account", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };
  const [editing, setEditing] = useState(false);
  const [regionText, setRegionText] = useState(a.regions.join(", "));
  const saveRegions = async () => {
    const regions = [...new Set(regionText.split(/[\s,]+/).map((r) => r.trim()).filter(Boolean))];
    if (regions.length === 0) {
      toast.error("Add at least one region");
      return;
    }
    setBusy(true);
    try {
      await api.cloudAccounts.setRegions(a.id, regions);
      void qc.invalidateQueries({ queryKey: qk.cloudAccounts });
      toast.success("Regions saved", { description: "The next scan reads these regions." });
      setEditing(false);
    } catch (e) {
      toast.error("Couldn't save the regions", { description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="flex flex-wrap items-center gap-3 py-2.5">
      <Cloud className="size-4 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">
          {a.display_name} <span className="font-mono text-xs font-normal text-muted-foreground">{a.account_id}</span>
        </p>
        <p className="truncate font-mono text-[11px] text-muted-foreground">
          {a.regions.join(", ")} · {a.last_scanned_at ? `scanned ${relTime(a.last_scanned_at)}` : "not scanned yet"}
        </p>
        {a.last_error && <p className="mt-0.5 text-xs text-danger">{a.last_error}</p>}
        {editing && (
          <form
            className="mt-2 flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void saveRegions();
            }}
          >
            <Label htmlFor={`regions-${a.id}`} className="sr-only">
              Regions for {a.display_name}
            </Label>
            <Input
              id={`regions-${a.id}`}
              value={regionText}
              onChange={(e) => setRegionText(e.target.value)}
              placeholder="us-east-1, eu-north-1"
              className="h-8 max-w-xs font-mono text-xs"
            />
            <Button type="submit" size="sm" className={blackPill} disabled={busy}>
              Save
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() => {
                setRegionText(a.regions.join(", "));
                setEditing(false);
              }}
            >
              Cancel
            </Button>
          </form>
        )}
      </div>
      <Pill tone={a.status === "connected" ? "good" : a.status === "scanning" ? "lilac" : "bad"}>{a.status}</Pill>
      {a.provider === "demo_aws" && <Pill tone="coral">demo</Pill>}
      {canRemove && a.provider !== "demo_aws" && !editing && (
        <Button variant="ghost" size="icon-sm" aria-label={`Edit regions for ${a.display_name}`} disabled={busy} onClick={() => setEditing(true)}>
          <Pencil />
        </Button>
      )}
      {canRemove && a.provider !== "demo_aws" && (
        <Button variant="ghost" size="icon-sm" aria-label={`Disconnect ${a.display_name}`} disabled={busy} onClick={remove}>
          <Trash2 />
        </Button>
      )}
    </li>
  );
}

function AwsStep({ isAdmin, canTemplate, onDone }: { isAdmin: boolean; canTemplate: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const tpl = useAwsTemplate(canTemplate);
  const accounts = useCloudAccounts();
  const [name, setName] = useState("Production");
  const [arn, setArn] = useState("");
  const [regions, setRegions] = useState<string[]>(["us-east-1"]);
  const [extraRegion, setExtraRegion] = useState("");
  const [bucket, setBucket] = useState("");
  const [prefix, setPrefix] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const arnValid = ROLE_ARN_RE.test(arn.trim());
  const toggleRegion = (r: string) => setRegions((cur) => (cur.includes(r) ? cur.filter((x) => x !== r) : [...cur, r]));
  const addRegion = () => {
    const r = extraRegion.trim().toLowerCase();
    if (/^[a-z]{2}(-gov)?-[a-z]+-\d$/.test(r) && !regions.includes(r)) setRegions((cur) => [...cur, r]);
    setExtraRegion("");
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const acct = await api.cloudAccounts.create({
        display_name: name.trim() || "AWS account",
        role_arn: arn.trim(),
        regions,
        tf_state_bucket: bucket.trim() || null,
        tf_state_prefix: prefix.trim() || null,
      });
      void qc.invalidateQueries({ queryKey: qk.cloudAccounts });
      toast.success("AWS account verified", { description: `Assumed the role in ${acct.account_id}.` });
      setArn("");
      onDone();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      <GlassPanel>
        <PanelHeader
          title="1. Create the read-only role"
          description="Launch the CloudFormation stack in the AWS account you want SnipOps to analyze. It creates a ReadOnly + Cost Explorer role trusted by SnipOps with your external ID."
        />
        <div className="space-y-4 px-5 pb-5 pt-4">
          {!canTemplate ? (
            <p className="text-xs text-muted-foreground">Viewers can&apos;t generate onboarding templates.</p>
          ) : tpl.isPending ? (
            <div className="space-y-2">
              <Skeleton className="h-9 w-48 rounded-full" />
              <Skeleton className="h-40 w-full" />
            </div>
          ) : tpl.isError ? (
            <ErrorState error={tpl.error} onRetry={() => void tpl.refetch()} title="Couldn't generate the template" className="py-6" />
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Button asChild className={blackPill}>
                  <a href={tpl.data.launch_stack_url} target="_blank" rel="noreferrer">
                    <ExternalLink /> Launch stack in AWS
                  </a>
                </Button>
                <dl className="flex flex-wrap gap-2 text-xs">
                  <div className="rounded-lg bg-foreground/[0.04] px-2.5 py-1.5">
                    <dt className="inline text-muted-foreground">External ID </dt>
                    <dd className="inline font-mono">{tpl.data.external_id}</dd>
                  </div>
                  <div className="rounded-lg bg-foreground/[0.04] px-2.5 py-1.5">
                    <dt className="inline text-muted-foreground">SnipOps account </dt>
                    <dd className="inline font-mono">{tpl.data.snipops_account_id}</dd>
                  </div>
                </dl>
              </div>
              <Tabs defaultValue="cfn" className="gap-2">
                <TabsList className="rounded-full bg-foreground/[0.05] p-1">
                  <TabsTrigger value="cfn" className="rounded-full px-3 text-xs">
                    CloudFormation
                  </TabsTrigger>
                  <TabsTrigger value="tf" className="rounded-full px-3 text-xs">
                    Terraform
                  </TabsTrigger>
                </TabsList>
                <TabsContent value="cfn">
                  <CodeBlock code={tpl.data.cloudformation_yaml} lang="yaml" filename="snipops-role.yaml" maxHeight={280} />
                </TabsContent>
                <TabsContent value="tf">
                  <CodeBlock code={tpl.data.terraform_hcl} lang="hcl" filename="snipops-role.tf" maxHeight={280} />
                </TabsContent>
              </Tabs>
            </>
          )}
        </div>
      </GlassPanel>

      <GlassPanel>
        <PanelHeader title="2. Verify the role" description="SnipOps calls sts:AssumeRole with your external ID before saving anything." />
        <form onSubmit={submit} className="space-y-4 px-5 pb-5 pt-4">
          {!isAdmin && <AdminNotice />}
          <fieldset disabled={!isAdmin || busy} className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="acct-name">Display name</Label>
              <Input id="acct-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="role-arn">Role ARN</Label>
              <Input
                id="role-arn"
                value={arn}
                onChange={(e) => setArn(e.target.value)}
                placeholder="arn:aws:iam::123456789012:role/SnipOpsReadOnly"
                className="font-mono text-xs"
                aria-invalid={arn.length > 0 && !arnValid}
                aria-describedby="role-arn-hint"
              />
              <p id="role-arn-hint" className={cn("text-[11px]", arn && !arnValid ? "text-danger" : "text-muted-foreground")}>
                {arn && !arnValid ? "Expected arn:aws:iam::<12-digit account>:role/<name>" : "Shown in the stack's Outputs tab as RoleArn."}
              </p>
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label>Regions to scan</Label>
              <div className="flex flex-wrap gap-1.5">
                {[...new Set([...COMMON_REGIONS, ...regions])].map((r) => {
                  const on = regions.includes(r);
                  return (
                    <button
                      key={r}
                      type="button"
                      onClick={() => toggleRegion(r)}
                      aria-pressed={on}
                      className={cn(
                        "h-7 rounded-full px-3 font-mono text-[11px] ring-1 ring-inset transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        on ? "bg-coral/15 text-foreground ring-coral/40" : "text-muted-foreground ring-border hover:bg-foreground/[0.04]",
                      )}
                    >
                      {r}
                    </button>
                  );
                })}
                <Input
                  value={extraRegion}
                  onChange={(e) => setExtraRegion(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addRegion();
                    }
                  }}
                  onBlur={addRegion}
                  placeholder="add region"
                  aria-label="Add another region"
                  className="h-7 w-32 rounded-full font-mono text-[11px]"
                />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tf-bucket">
                Terraform state bucket <span className="font-normal text-muted-foreground">(optional)</span>
              </Label>
              <Input id="tf-bucket" value={bucket} onChange={(e) => setBucket(e.target.value)} placeholder="acme-tf-state" className="font-mono text-xs" maxLength={63} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="tf-prefix">
                State key prefix <span className="font-normal text-muted-foreground">(optional)</span>
              </Label>
              <Input id="tf-prefix" value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="env/prod/" className="font-mono text-xs" />
            </div>
          </fieldset>
          {error && (
            <p role="alert" className="rounded-lg bg-danger/10 px-3 py-2 text-xs text-danger">
              {error}
            </p>
          )}
          <div className="flex items-center gap-3">
            <Button type="submit" className={blackPill} disabled={!isAdmin || busy || !arnValid || regions.length === 0}>
              {busy ? <Loader2 className="animate-spin" /> : <ShieldCheck />} {busy ? "Assuming role…" : "Verify and connect"}
            </Button>
            <p className="text-xs text-muted-foreground">Tier-1 IaC mapping reads the state bucket when you provide it.</p>
          </div>
        </form>
      </GlassPanel>

      {(accounts.data?.items.length ?? 0) > 0 && (
        <GlassPanel>
          <PanelHeader title="Connected accounts" />
          <ul className="divide-y px-5 pb-2 pt-1">
            {accounts.data!.items.map((a) => (
              <AccountRow key={a.id} a={a} canRemove={isAdmin} />
            ))}
          </ul>
        </GlassPanel>
      )}
    </div>
  );
}

function GithubStep({ isAdmin, onDone }: { isAdmin: boolean; onDone: () => void }) {
  const qc = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const conns = useGitConnections();
  const [installation, setInstallation] = useState<GithubCallbackResult | null>(null);
  const [repo, setRepo] = useState("");
  const [branch, setBranch] = useState("");
  const [rootDir, setRootDir] = useState(".");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const consumed = useRef(false);

  const lookup = async (id: number, code: string, setupAction?: string) => {
    setError(null);
    setBusy(true);
    try {
      const res = await api.git.githubCallback(id, code, setupAction);
      setInstallation(res);
      const first = res.repositories[0];
      if (first) {
        setRepo(first.full_name);
        setBranch(first.default_branch);
      }
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  // GitHub redirects back with ?installation_id=&code=&setup_action= after the app is installed.
  // The one-time code proves the installation is yours; an installation id alone is not accepted.
  const instParam = sp.get("installation_id");
  useEffect(() => {
    if (!instParam || consumed.current || !isAdmin) return;
    consumed.current = true;
    const setup = sp.get("setup_action") ?? undefined;
    void lookup(Number(instParam), sp.get("code") ?? "", setup);
    const next = new URLSearchParams(sp.toString());
    next.delete("installation_id");
    next.delete("setup_action");
    next.delete("code");
    next.delete("state");
    next.set("step", "github");
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [instParam, isAdmin]);

  const connect = async () => {
    if (!installation || !repo) return;
    setError(null);
    setBusy(true);
    try {
      await api.git.create({ installation_id: installation.installation_id, grant: installation.grant, repo_full_name: repo, default_branch: branch || undefined, root_dir: rootDir || "." });
      void qc.invalidateQueries({ queryKey: qk.gitConnections });
      toast.success("Repository connected", { description: repo });
      setInstallation(null);
      onDone();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const installUrl = GITHUB_APP_SLUG ? `https://github.com/apps/${GITHUB_APP_SLUG}/installations/new?state=onboarding` : null;

  return (
    <div className="space-y-4">
      <GlassPanel>
        <PanelHeader
          title="Install the SnipOps GitHub App"
          description="SnipOps reads Terraform to map resources to code and opens pull requests on a branch. It never pushes to your default branch."
        />
        <div className="space-y-4 px-5 pb-5 pt-4">
          {!isAdmin && <AdminNotice />}
          <div className="flex flex-wrap items-end gap-3">
            {installUrl && isAdmin && (
              <Button asChild className={blackPill}>
                <a href={installUrl}>
                  <FolderGit2 /> Install on GitHub
                </a>
              </Button>
            )}
            {isAdmin && busy && !installation && <Loader2 className="size-4 animate-spin" aria-label="Checking installation" />}
            <p className="max-w-md text-xs text-muted-foreground">
              {installUrl
                ? "GitHub sends you back here after installing. Already installed? Open it again and save the repository access."
                : "The GitHub App is not configured on this server (NEXT_PUBLIC_GITHUB_APP_SLUG)."}
            </p>
          </div>

          {installation && (
            <div className="space-y-3 rounded-xl border bg-card/60 p-4">
              <p className="text-xs text-muted-foreground">
                Installation <span className="font-mono text-foreground">{installation.installation_id}</span> can access {installation.repositories.length} repositories.
              </p>
              {installation.repositories.length === 0 ? (
                <p className="text-xs text-warning">Grant the app access to at least one repository on GitHub, then look it up again.</p>
              ) : (
                <div className="grid gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
                  <div className="space-y-1.5">
                    <Label className="text-xs">Repository</Label>
                    <Select
                      value={repo}
                      onValueChange={(v) => {
                        setRepo(v);
                        setBranch(installation.repositories.find((r) => r.full_name === v)?.default_branch ?? "");
                      }}
                    >
                      <SelectTrigger className="w-full font-mono text-xs" aria-label="Repository">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {installation.repositories.map((r) => (
                          <SelectItem key={r.full_name} value={r.full_name} className="font-mono text-xs">
                            {r.full_name} {r.private && <Lock className="size-3 opacity-60" />}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="branch" className="text-xs">
                      Base branch
                    </Label>
                    <Input id="branch" value={branch} onChange={(e) => setBranch(e.target.value)} className="font-mono text-xs" />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="root-dir" className="text-xs">
                      Terraform root
                    </Label>
                    <Input id="root-dir" value={rootDir} onChange={(e) => setRootDir(e.target.value)} className="font-mono text-xs" />
                  </div>
                </div>
              )}
              <Button className={blackPill} disabled={busy || !repo} onClick={connect}>
                {busy ? <Loader2 className="animate-spin" /> : <FolderGit2 />} Connect repository
              </Button>
            </div>
          )}
          {error && (
            <p role="alert" className="rounded-lg bg-danger/10 px-3 py-2 text-xs text-danger">
              {error}
            </p>
          )}
        </div>
      </GlassPanel>

      {(conns.data?.items.length ?? 0) > 0 && (
        <GlassPanel>
          <PanelHeader title="Connected repositories" />
          <ul className="divide-y px-5 pb-2 pt-1">
            {conns.data!.items.map((c) => (
              <li key={c.id} className="flex items-center gap-3 py-2.5">
                <FolderGit2 className="size-4 shrink-0 text-muted-foreground" />
                <div className="min-w-0 flex-1">
                  <p className="truncate font-mono text-[13px]">{c.repo_full_name}</p>
                  <p className="truncate font-mono text-[11px] text-muted-foreground">
                    {c.default_branch} · {c.root_dir} · {c.iac_tool}
                  </p>
                </div>
                {c.provider === "demo_git" && <Pill tone="coral">demo</Pill>}
                <span className="text-xs text-muted-foreground">{relTime(c.created_at)}</span>
              </li>
            ))}
          </ul>
        </GlassPanel>
      )}
    </div>
  );
}

function ScanStep({ ready }: { ready: boolean }) {
  const { startScan, isRunning, starting, job, openOverlay } = useScan();
  const dash = useDashboard();
  const last = dash.data?.last_scan;
  const showJob = job ?? (last && last.status !== "completed" ? last : undefined);
  return (
    <GlassPanel>
      <PanelHeader
        title="Run the first scan"
        description="Inventory, 90 days of CloudWatch telemetry, ML workload classification, IaC mapping and blast-radius analysis."
      />
      <div className="space-y-4 px-5 pb-5 pt-4">
        {!ready && <p className="rounded-lg bg-warning/10 px-3 py-2 text-xs">Connect an AWS account first; the scan has nothing to read without it.</p>}
        <div className="flex flex-wrap items-center gap-3">
          <Button className={blackPill} disabled={!ready || starting} onClick={() => (isRunning ? openOverlay() : void startScan())}>
            {isRunning ? <Loader2 className="animate-spin" /> : <Radar />} {isRunning ? "View running scan" : "Start scan"}
          </Button>
          {last?.status === "completed" && (
            <>
              <span className="text-xs text-muted-foreground">Last scan finished {relTime(last.finished_at)}</span>
              <Button asChild variant="outline" size="sm" className="rounded-full">
                <Link href="/dashboard">Open dashboard</Link>
              </Button>
            </>
          )}
        </div>
        {showJob && <JobProgress job={showJob} />}
      </div>
    </GlassPanel>
  );
}

export function OnboardingView() {
  const me = useMe();
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const accounts = useCloudAccounts();
  const conns = useGitConnections();
  const dash = useDashboard();

  const role = me.data?.user.role;
  const isAdmin = role === "admin";
  const demo = !!me.data?.org.is_demo_mode;
  const realAccounts = (accounts.data?.items ?? []).filter((a) => a.provider !== "demo_aws");
  const awsDone = demo ? realAccounts.length > 0 : (accounts.data?.items.length ?? 0) > 0;
  const gitDone = (conns.data?.items ?? []).some((c) => c.provider !== "demo_git");
  const scanDone = awsDone && dash.data?.last_scan?.status === "completed";

  const steps = [
    { key: "aws" as const, title: "Connect AWS", hint: "Read-only IAM role", done: awsDone },
    { key: "github" as const, title: "Connect GitHub", hint: "Terraform repository", done: gitDone },
    { key: "scan" as const, title: "First scan", hint: "Find the waste", done: !!scanDone },
  ];
  const firstOpen = steps.find((s) => !s.done)?.key ?? "scan";
  const stepParam = sp.get("step") as StepKey | null;
  const active: StepKey = stepParam && steps.some((s) => s.key === stepParam) ? stepParam : sp.get("installation_id") ? "github" : firstOpen;

  const go = (k: StepKey) => {
    const next = new URLSearchParams(sp.toString());
    next.set("step", k);
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };

  const loading = me.isPending || accounts.isPending || conns.isPending;
  const loadError = accounts.error ?? conns.error;
  const completed = steps.filter((s) => s.done).length;

  return (
    <div className="mx-auto w-full max-w-[1200px] space-y-5 px-4 py-6 sm:px-6">
      <PageHeader
        eyebrow="Setup"
        title="Connect your cloud"
        meta={loading ? undefined : `${completed}/3`}
        actions={
          <p className="max-w-xs text-xs text-muted-foreground">
            Read-only access. SnipOps changes infrastructure only through pull requests you merge.
          </p>
        }
      />

      {demo && (
        <div className="flex items-start gap-2.5 rounded-xl border border-coral/25 bg-coral/[0.07] px-4 py-3 text-xs">
          <FlaskConical className="mt-0.5 size-4 shrink-0 text-coral" />
          <p>
            You&apos;re exploring the Acme Cloud Corp sandbox. Connecting a real AWS account and repository here adds them alongside the demo data.
          </p>
        </div>
      )}

      {loadError ? (
        <GlassPanel>
          <ErrorState
            error={loadError}
            onRetry={() => {
              void accounts.refetch();
              void conns.refetch();
            }}
            title="Couldn't load your connections"
          />
        </GlassPanel>
      ) : loading ? (
        <div className="grid gap-5 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <Skeleton className="h-48 rounded-2xl" />
          <Skeleton className="h-96 rounded-2xl" />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <div className="min-w-0 lg:sticky lg:top-4 lg:self-start">
            <StepRail steps={steps} active={active} onSelect={go} />
          </div>
          <div className="min-w-0">
            {active === "aws" && <AwsStep isAdmin={isAdmin} canTemplate={role !== "viewer"} onDone={() => go("github")} />}
            {active === "github" && <GithubStep isAdmin={isAdmin} onDone={() => go("scan")} />}
            {active === "scan" && <ScanStep ready={(accounts.data?.items.length ?? 0) > 0} />}
          </div>
        </div>
      )}
    </div>
  );
}
