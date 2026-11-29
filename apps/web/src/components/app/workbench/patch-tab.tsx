"use client";

import { AlertTriangle, FileCode2, Wrench } from "lucide-react";
import { CodeBlock, EmptyState, GlassPanel, HclDiff, PanelHeader, Pill, parseUnifiedDiff } from "@/components/app/primitives";
import type { FindingDetail } from "@/lib/api/types";

export { parseUnifiedDiff };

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
  const preview = finding.patch_preview;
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
          <div className="mt-3 border-t pb-3">
            {!preview ? (
              <EmptyState title="No patch generated" className="py-8" />
            ) : !preview.success ? (
              <p className="m-5 rounded-lg bg-danger/10 p-3 text-xs text-danger">{preview.error ?? "The patcher could not produce a diff."}</p>
            ) : (
              <HclDiff diff={preview.unified_diff} />
            )}
          </div>
          <div className="border-t px-5 py-3 text-xs text-muted-foreground">
            On PR creation the patch is validated offline on a throwaway copy: <span className="font-mono">terraform fmt</span>, <span className="font-mono">validate</span>, <span className="font-mono">tflint</span>. Results appear on the pull request.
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
