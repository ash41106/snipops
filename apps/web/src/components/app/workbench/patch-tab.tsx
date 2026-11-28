"use client";

import { useMemo } from "react";
import dynamic from "next/dynamic";
import { useTheme } from "next-themes";
import { AlertTriangle, FileCode2, GitBranch, Wrench } from "lucide-react";
import { CodeBlock, EmptyState, GlassPanel, PanelHeader, Pill } from "@/components/app/primitives";
import { Skeleton } from "@/components/ui/skeleton";
import type { FindingDetail } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const DiffViewer = dynamic(() => import("react-diff-viewer-continued"), {
  ssr: false,
  loading: () => <Skeleton className="h-32 w-full" />,
});

interface Hunk {
  oldStart: number;
  oldText: string;
  newText: string;
}
interface FileDiff {
  path: string;
  added: number;
  removed: number;
  hunks: Hunk[];
}

/** Parse a unified diff (as produced by the Go hcl-patcher) into per-file hunks with old/new text. */
export function parseUnifiedDiff(diff: string): FileDiff[] {
  const files: FileDiff[] = [];
  let file: FileDiff | null = null;
  let hunk: { oldStart: number; o: string[]; n: string[] } | null = null;
  const flush = () => {
    if (file && hunk) file.hunks.push({ oldStart: hunk.oldStart, oldText: hunk.o.join("\n"), newText: hunk.n.join("\n") });
    hunk = null;
  };
  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith("diff --git")) {
      flush();
      const m = /b\/(.+)$/.exec(line);
      file = { path: m?.[1] ?? "file", added: 0, removed: 0, hunks: [] };
      files.push(file);
    } else if (line.startsWith("+++ ")) {
      const p = line.slice(4).replace(/^b\//, "");
      if (!file) {
        file = { path: p, added: 0, removed: 0, hunks: [] };
        files.push(file);
      } else if (p !== "/dev/null") file.path = p;
    } else if (line.startsWith("--- ")) {
      if (!file || file.hunks.length > 0 || hunk) {
        flush();
        file = { path: line.slice(4).replace(/^a\//, ""), added: 0, removed: 0, hunks: [] };
        files.push(file);
      }
    } else if (line.startsWith("@@")) {
      flush();
      const m = /@@ -(\d+)/.exec(line);
      hunk = { oldStart: m ? Number(m[1]) : 1, o: [], n: [] };
    } else if (hunk && file) {
      if (line.startsWith("+")) {
        hunk.n.push(line.slice(1));
        file.added++;
      } else if (line.startsWith("-")) {
        hunk.o.push(line.slice(1));
        file.removed++;
      } else if (line.startsWith("\\")) {
        /* "\ No newline at end of file" */
      } else {
        const t = line.startsWith(" ") ? line.slice(1) : line;
        hunk.o.push(t);
        hunk.n.push(t);
      }
    }
  }
  flush();
  return files.filter((f) => f.hunks.length > 0);
}

const diffStyles = {
  variables: {
    light: {
      diffViewerBackground: "transparent",
      addedBackground: "rgb(62 157 122 / 0.14)",
      addedGutterBackground: "rgb(62 157 122 / 0.22)",
      removedBackground: "rgb(200 71 63 / 0.12)",
      removedGutterBackground: "rgb(200 71 63 / 0.2)",
      wordAddedBackground: "rgb(62 157 122 / 0.32)",
      wordRemovedBackground: "rgb(200 71 63 / 0.28)",
      gutterBackground: "#f6eee7",
      gutterColor: "#6f6461",
      emptyLineBackground: "transparent",
      codeFoldBackground: "#f3eae2",
      codeFoldGutterBackground: "#efe3d9",
      codeFoldContentColor: "#6f6461",
      diffViewerColor: "#1e1817",
    },
    dark: {
      diffViewerBackground: "transparent",
      addedBackground: "rgb(79 191 151 / 0.14)",
      addedGutterBackground: "rgb(79 191 151 / 0.2)",
      removedBackground: "rgb(239 106 96 / 0.14)",
      removedGutterBackground: "rgb(239 106 96 / 0.22)",
      wordAddedBackground: "rgb(79 191 151 / 0.3)",
      wordRemovedBackground: "rgb(239 106 96 / 0.3)",
      gutterBackground: "#1a1513",
      gutterColor: "#a89c97",
      emptyLineBackground: "transparent",
      codeFoldBackground: "#221c1a",
      codeFoldGutterBackground: "#1f1917",
      codeFoldContentColor: "#a89c97",
      diffViewerColor: "#f5ece6",
    },
  },
  contentText: { fontFamily: "var(--font-geist-mono), ui-monospace, monospace", fontSize: "12px", lineHeight: "1.6" },
  gutter: { minWidth: 36 },
};

function MappingCard({ finding }: { finding: FindingDetail }) {
  const m = finding.iac_mapping;
  if (!m) return null;
  const rows: [string, string | null][] = [
    ["Repository", m.repo],
    ["File", m.file_path ? `${m.file_path}${m.line_start ? `:${m.line_start}${m.line_end && m.line_end !== m.line_start ? `–${m.line_end}` : ""}` : ""}` : null],
    ["Terraform address", m.tf_address],
    ["Module dir", m.module_dir],
    ["State key", m.state_key],
    ["Origin hint", m.origin_hint],
  ];
  const tierLabel = m.mode === "clickops" ? "ClickOps (no IaC found)" : `Tier ${m.tier} · ${m.resolver}`;
  return (
    <GlassPanel>
      <PanelHeader
        title="Cloud-to-code mapping"
        description={tierLabel}
        actions={
          <div className="text-right">
            <span className="num-display text-3xl leading-none">{(m.confidence * 100).toFixed(0)}%</span>
            <p className="text-[10px] uppercase tracking-wider text-muted-foreground">confidence</p>
          </div>
        }
      />
      <div className="space-y-3 px-5 pb-4 pt-3">
        <p className="text-[13px] leading-relaxed">{m.reasoning}</p>
        <dl className="grid gap-x-6 text-xs sm:grid-cols-2">
          {rows.filter(([, v]) => v).map(([k, v]) => (
            <div key={k} className="flex justify-between gap-3 border-b border-dashed py-1.5">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="truncate font-mono" title={v ?? ""}>{v}</dd>
            </div>
          ))}
        </dl>
        {m.patch_plan.length > 0 && (
          <div>
            <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted-foreground"><Wrench className="size-3.5" /> Patch plan</p>
            <ul className="space-y-1">
              {m.patch_plan.map((op, i) => (
                <li key={i} className="rounded-lg bg-foreground/5 px-2.5 py-1.5 font-mono text-[11px]">
                  <span className="text-coral">{op.op}</span> {op.block_type}.{op.block_labels.join(".")}
                  {op.attr && <> · {op.attr}{op.value !== null && <> = <span className="text-success">{op.value}</span></>}</>}
                  <span className="text-muted-foreground"> — {op.file}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </GlassPanel>
  );
}

function ReferencesCard({ finding }: { finding: FindingDetail }) {
  const m = finding.iac_mapping;
  const orphaned = finding.patch_preview?.orphaned_references ?? [];
  const refs = m?.references ?? [];
  if (!refs.length && !orphaned.length) return null;
  return (
    <GlassPanel>
      <PanelHeader title="Code references" description={`${refs.length} reference(s) to this resource in the repository`} actions={orphaned.length > 0 ? <Pill tone="bad"><AlertTriangle className="size-3" />{orphaned.length} orphaned</Pill> : undefined} />
      <ul className="divide-y px-5 pb-3 pt-2">
        {refs.map((r, i) => (
          <li key={i} className="flex items-start gap-3 py-2 text-xs">
            <FileCode2 className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
            <div className="min-w-0 flex-1">
              <p className="truncate font-mono text-[12px]">{r.file_path}:{r.line}</p>
              <p className="truncate font-mono text-muted-foreground" title={r.expression}>{r.block_address ? `${r.block_address}${r.attribute ? `.${r.attribute}` : ""} = ` : ""}{r.expression}</p>
            </div>
            {r.removed_by_patch ? <Pill tone="good">removed by patch</Pill> : <Pill tone="warn">untouched</Pill>}
          </li>
        ))}
        {orphaned.map((r, i) => (
          <li key={`o${i}`} className="flex items-start gap-3 py-2 text-xs">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-danger" />
            <div className="min-w-0 flex-1">
              <p className="truncate font-mono text-[12px]">{r.file_path}:{r.line}</p>
              <p className="truncate font-mono text-muted-foreground">{r.expression}</p>
            </div>
            <Pill tone="bad">orphaned</Pill>
          </li>
        ))}
      </ul>
    </GlassPanel>
  );
}

export function PatchTab({ finding }: { finding: FindingDetail }) {
  const { resolvedTheme } = useTheme();
  const preview = finding.patch_preview;
  const files = useMemo(() => (preview?.unified_diff ? parseUnifiedDiff(preview.unified_diff) : []), [preview]);
  const clickops = finding.iac_mapping?.mode === "clickops";
  const runbook = finding.runbook_sh ?? finding.iac_mapping?.runbook_sh ?? null;
  const rid = finding.resource.resource_id;

  if (!finding.iac_mapping && !preview && !runbook)
    return (
      <GlassPanel>
        <EmptyState title="No IaC mapping for this finding" description="The cloud-to-code mapper has not produced a patch or runbook for this resource." />
      </GlassPanel>
    );

  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        <MappingCard finding={finding} />
        <ReferencesCard finding={finding} />
      </div>

      {!clickops && (
        <GlassPanel className="overflow-hidden">
          <PanelHeader
            title="HCL patch preview"
            description="Produced by the Go hcl-patcher; comments and whitespace preserved"
            actions={preview && <Pill tone={preview.success ? "good" : "bad"}>{preview.success ? `${preview.files_changed.length} file(s) · ${preview.lines_changed} lines` : "patch failed"}</Pill>}
          />
          <div className="mt-3 space-y-4 border-t px-0 pb-3">
            {!preview ? (
              <EmptyState title="No patch generated" className="py-8" />
            ) : !preview.success ? (
              <p className="m-5 rounded-lg bg-danger/10 p-3 text-xs text-danger">{preview.error ?? "The patcher could not produce a diff."}</p>
            ) : files.length === 0 ? (
              <EmptyState title="Patch is empty" description="The patcher produced no textual changes." className="py-8" />
            ) : (
              files.map((f) => (
                <div key={f.path}>
                  <div className="flex items-center gap-2 border-b bg-muted/40 px-4 py-1.5 font-mono text-xs">
                    <GitBranch className="size-3.5 text-muted-foreground" />
                    <span className="truncate">{f.path}</span>
                    <span className="ml-auto text-success">+{f.added}</span>
                    <span className="text-danger">−{f.removed}</span>
                  </div>
                  <div className={cn("scroll-thin overflow-x-auto text-[12px]")}>
                    {f.hunks.map((h, i) => (
                      <DiffViewer
                        key={i}
                        oldValue={h.oldText}
                        newValue={h.newText}
                        splitView
                        useDarkTheme={resolvedTheme === "dark"}
                        hideLineNumbers={false}
                        linesOffset={h.oldStart - 1}
                        leftTitle={i === 0 ? "Current" : undefined}
                        rightTitle={i === 0 ? "Patched" : undefined}
                        styles={diffStyles}
                      />
                    ))}
                  </div>
                </div>
              ))
            )}
          </div>
          <div className="border-t px-5 py-3 text-xs text-muted-foreground">
            On PR creation the patch is validated in an air-gapped sandbox: <span className="font-mono">terraform fmt</span>, <span className="font-mono">validate</span>, <span className="font-mono">tflint</span>. Results appear on the pull request.
          </div>
        </GlassPanel>
      )}

      {clickops ? (
        runbook ? (
          <GlassPanel>
            <PanelHeader title="Verified Ops Runbook" description="This resource isn't managed by Terraform, so SnipOps generates a reviewed runbook instead of a code patch." />
            <div className="p-5 pt-3">
              <CodeBlock code={runbook} lang="bash" filename={`runbook_${rid}.sh`} maxHeight={520} />
            </div>
          </GlassPanel>
        ) : (
          <GlassPanel>
            <EmptyState title="No runbook available" description="The runbook generator did not return steps for this finding." />
          </GlassPanel>
        )
      ) : (
        <GlassPanel>
          <PanelHeader title="Rollback script" description="Deterministic, executable. Ships inside the PR body and downloads from the PR page." />
          <div className="p-5 pt-3">
            {finding.rollback_preview ? (
              <CodeBlock code={finding.rollback_preview} lang="bash" filename={`rollback_${rid}.sh`} maxHeight={420} />
            ) : (
              <p className="text-xs text-muted-foreground">No rollback preview is available for this action.</p>
            )}
          </div>
        </GlassPanel>
      )}
    </div>
  );
}
