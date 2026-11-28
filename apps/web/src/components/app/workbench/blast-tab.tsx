"use client";

import "@xyflow/react/dist/style.css";
import { memo, useMemo } from "react";
import { Background, BackgroundVariant, Controls, Handle, MiniMap, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useTheme } from "next-themes";
import { CheckCircle2, FileCode2, Globe2, Server, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { GlassPanel, PanelHeader, Pill, type Tone } from "@/components/app/primitives";
import type { FindingDetail, GraphEdge, GraphNode, GraphNodeType } from "@/lib/api/types";
import { dateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

type NodeData = Record<string, unknown> & { label?: string };

const str = (v: unknown): string | null => (typeof v === "string" || typeof v === "number" ? String(v) : null);

const NODE_STYLE: Record<GraphNodeType, { ring: string; icon: React.ReactNode; kicker: string }> = {
  targetResource: { ring: "border-coral/70 shadow-[0_0_0_4px_color-mix(in_oklab,var(--coral)_18%,transparent)]", icon: <Server className="size-4 text-coral" />, kicker: "Target" },
  dependency: { ring: "border-border", icon: <Globe2 className="size-4 text-chart-3" />, kicker: "Dependency" },
  iacFile: { ring: "border-gold/60", icon: <FileCode2 className="size-4 text-warning" />, kicker: "IaC" },
  intent: { ring: "border-lilac/70", icon: <ShieldAlert className="size-4 text-chart-3" />, kicker: "Intent" },
  policy: { ring: "border-success/50", icon: <ShieldCheck className="size-4 text-success" />, kicker: "Policy" },
};

const FlowNode = memo(function FlowNode({ data, type }: NodeProps) {
  const d = data as NodeData;
  const t = (type as GraphNodeType) in NODE_STYLE ? (type as GraphNodeType) : "dependency";
  const s = NODE_STYLE[t];
  const traffic = d.trafficActive;
  const chips = [str(d.resourceType), str(d.env), str(d.status), d.tier !== undefined ? `tier ${str(d.tier)}` : null].filter(Boolean) as string[];
  return (
    <div className={cn("w-[210px] rounded-xl border bg-card px-3 py-2.5 shadow-md", s.ring)}>
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0 !bg-muted-foreground/60" />
      <div className="flex items-center gap-2">
        {s.icon}
        <span className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground">{s.kicker}</span>
        {typeof traffic === "boolean" && (
          <span className={cn("ml-auto size-2 rounded-full", traffic ? "bg-danger" : "bg-success")} title={traffic ? "Traffic active" : "No traffic"} />
        )}
      </div>
      <p className="mt-1 break-words font-mono text-[12px] font-medium leading-snug">{d.label ?? "—"}</p>
      {chips.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          {chips.map((c) => (
            <span key={c} className="rounded bg-foreground/6 px-1.5 py-px font-mono text-[10px] text-muted-foreground">
              {c}
            </span>
          ))}
        </div>
      )}
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0 !bg-muted-foreground/60" />
    </div>
  );
});

const nodeTypes = { targetResource: FlowNode, dependency: FlowNode, iacFile: FlowNode, intent: FlowNode, policy: FlowNode };

const RISK_COLOR: Record<GraphEdge["risk"], string> = {
  safe: "var(--success)",
  info: "var(--muted-foreground)",
  warning: "var(--warning)",
  blocking: "var(--danger)",
};

/** Used only when the API omits positions: columns by node type. */
function fallbackPosition(n: GraphNode, idx: Record<string, number>) {
  const col = { dependency: 0, iacFile: 0, targetResource: 1, intent: 2, policy: 2 }[n.type] ?? 0;
  const row = idx[n.type] ?? 0;
  idx[n.type] = row + 1;
  return { x: col * 320, y: row * 130 + (n.type === "targetResource" ? 60 : 0) };
}

function toFlow(finding: FindingDetail): { nodes: Node[]; edges: Edge[] } {
  const idx: Record<string, number> = {};
  const nodes: Node[] = finding.blast_radius_graph.nodes.map((n) => ({
    id: n.id,
    type: n.type,
    position: n.position ?? fallbackPosition(n, idx),
    data: n.data,
    draggable: true,
  }));
  const edges: Edge[] = finding.blast_radius_graph.edges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    label: e.label,
    animated: e.risk === "blocking" || e.risk === "warning",
    style: { stroke: RISK_COLOR[e.risk], strokeWidth: e.risk === "blocking" ? 2.5 : 1.75 },
    labelStyle: { fill: "var(--foreground)", fontSize: 11, fontWeight: 500 },
    labelBgStyle: { fill: "var(--card)", stroke: RISK_COLOR[e.risk], strokeWidth: 1 },
    labelBgPadding: [6, 4],
    labelBgBorderRadius: 6,
  }));
  return { nodes, edges };
}

const RISK_TONE: Record<string, Tone> = { NONE: "good", LOW: "good", MEDIUM: "warn", HIGH: "bad" };

function SafetyPanel({ finding }: { finding: FindingDetail }) {
  const items = finding.safety_breakdown;
  return (
    <GlassPanel>
      <PanelHeader title="Safety score breakdown" description="Deterministic; every deduction is auditable" actions={<span className="num-display text-3xl leading-none">{finding.safety_score.toFixed(3)}</span>} />
      <ul className="mt-3 divide-y px-5 pb-3">
        {items.length === 0 && <li className="py-2 text-xs text-muted-foreground">No safety checks recorded.</li>}
        {items.map((it) => (
          <li key={it.check} className="flex gap-2.5 py-2.5">
            {it.passed ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" /> : <XCircle className={cn("mt-0.5 size-4 shrink-0", it.blocking ? "text-danger" : "text-warning")} />}
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <p className="text-[13px] font-medium">{it.check.replace(/_/g, " ")}</p>
                {it.blocking && <Pill tone="bad">blocking</Pill>}
                <span className={cn("ml-auto font-mono text-xs tabular-nums", it.impact < 0 ? "text-danger" : "text-muted-foreground")}>{it.impact === 0 ? "±0.000" : it.impact.toFixed(3)}</span>
              </div>
              <p className="mt-0.5 text-xs leading-snug text-muted-foreground">{it.detail}</p>
            </div>
          </li>
        ))}
      </ul>
    </GlassPanel>
  );
}

function IntentPanel({ finding }: { finding: FindingDetail }) {
  const intent = finding.intent;
  const explanation = intent?.explanation || finding.intent_explanation;
  return (
    <GlassPanel>
      <PanelHeader
        title="Intent guardrail"
        description={intent ? `Analyzer · ${intent.analyzer}` : "Scans tags, comments, commits and READMEs for intent to keep this resource"}
        actions={intent && <Pill tone={RISK_TONE[intent.risk_level] ?? "neutral"}>{intent.risk_level} risk</Pill>}
      />
      <div className="space-y-3 px-5 pb-4 pt-3 text-sm">
        {!intent && !explanation && <p className="text-xs text-muted-foreground">No intent signals were evaluated for this resource.</p>}
        {explanation && <p className="text-[13px] leading-relaxed">{explanation}</p>}
        {intent && intent.flags.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {intent.flags.map((f) => (
              <Pill key={f} tone="lilac" mono>
                {f}
              </Pill>
            ))}
          </div>
        )}
        {intent?.evidence.map((ev, i) => (
          <blockquote key={i} className="rounded-lg border-l-2 border-coral bg-foreground/[0.04] px-3 py-2">
            <p className="text-[13px] italic leading-snug">“{ev.text}”</p>
            <p className="mt-1 font-mono text-[11px] text-muted-foreground">
              {ev.source}
              {ev.location ? ` · ${ev.location}` : ""}
            </p>
          </blockquote>
        ))}
      </div>
    </GlassPanel>
  );
}

function RuntimePanel({ finding }: { finding: FindingDetail }) {
  const r = finding.runtime;
  if (!r) return null;
  const cells: [string, string | number][] = [
    ["CloudTrail events 90d", r.cloudtrail_events_90d],
    ["Mutating events 90d", r.cloudtrail_mutating_events_90d],
    ["Active target groups", r.active_target_groups],
    ["TG requests 30d", r.target_group_requests_30d],
    ["Route53 records", r.route53_records],
    ["Security group refs", r.security_group_refs],
    ["Network interfaces", r.network_interfaces],
    ["CloudWatch alarms", r.cloudwatch_alarms],
    ["Auto Scaling groups", r.autoscaling_groups],
    ["Route tables", r.route_tables],
  ];
  return (
    <GlassPanel>
      <PanelHeader title="Runtime dependencies" description={`Last activity ${r.last_activity_at ? dateTime(r.last_activity_at) : "never observed"}`} />
      <dl className="grid grid-cols-2 gap-px px-5 pb-4 pt-3 text-xs">
        {cells.map(([k, v]) => (
          <div key={k} className="flex items-baseline justify-between gap-2 border-b border-dashed py-1.5 pr-3">
            <dt className="text-muted-foreground">{k}</dt>
            <dd className={cn("font-mono tabular-nums", Number(v) > 0 && /target|route|alarm|scaling|mutating/i.test(k) && "font-semibold text-warning")}>{typeof v === "number" ? v.toLocaleString("en-US") : v}</dd>
          </div>
        ))}
      </dl>
    </GlassPanel>
  );
}

export function BlastTab({ finding }: { finding: FindingDetail }) {
  const { resolvedTheme } = useTheme();
  const { nodes, edges } = useMemo(() => toFlow(finding), [finding]);
  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
      <GlassPanel className="overflow-hidden">
        <PanelHeader
          title="Blast-radius graph"
          description="Everything that touches this resource: runtime traffic, network, and code. Edge color = risk."
          actions={
            <div className="hidden flex-wrap justify-end gap-1 sm:flex">
              {(["safe", "info", "warning", "blocking"] as const).map((r) => (
                <span key={r} className="flex items-center gap-1 text-[10px] text-muted-foreground">
                  <span className="size-2 rounded-full" style={{ background: RISK_COLOR[r] }} />
                  {r}
                </span>
              ))}
            </div>
          }
        />
        <div className="mt-2 h-[560px] border-t">
          {nodes.length === 0 ? (
            <p className="p-6 text-sm text-muted-foreground">The blast-radius engine returned no graph for this finding.</p>
          ) : (
            <ReactFlow
              nodes={nodes}
              edges={edges}
              nodeTypes={nodeTypes}
              className={resolvedTheme === "dark" ? "dark" : undefined}
              fitView
              fitViewOptions={{ padding: 0.2 }}
              nodesConnectable={false}
              minZoom={0.3}
              proOptions={{ hideAttribution: true }}
            >
              <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="var(--border)" />
              <Controls showInteractive={false} />
              <MiniMap pannable zoomable className="!hidden sm:!block" nodeColor="var(--rose)" maskColor="rgb(0 0 0 / 0.08)" />
            </ReactFlow>
          )}
        </div>
      </GlassPanel>
      <div className="space-y-4">
        <SafetyPanel finding={finding} />
        <IntentPanel finding={finding} />
        <RuntimePanel finding={finding} />
      </div>
    </div>
  );
}
