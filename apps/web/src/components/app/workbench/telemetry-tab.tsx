"use client";

import { useMemo, useState } from "react";
import { Area, AreaChart, Brush, CartesianGrid, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, GlassPanel, PanelHeader, Pill, WorkloadBadge } from "@/components/app/primitives";
import type { FindingDetail, SeriesStats, TelemetryResponse, TelemetrySeries } from "@/lib/api/types";
import { metricLabel, metricValue, relTime, shortDate, usd } from "@/lib/format";
import { useTelemetry } from "@/lib/queries";

const SERIES_COLORS = ["var(--chart-1)", "var(--chart-3)", "var(--chart-2)", "var(--chart-5)", "var(--chart-4)"];

const num = (n: number | null | undefined, d = 2) => (n === null || n === undefined ? "—" : n.toFixed(d));

function fmtTick(ms: number) {
  return shortDate(new Date(ms).toISOString());
}

function MetricChart({
  series,
  color,
  data,
  domain,
  tele,
  showMarkerLabels,
}: {
  series: TelemetrySeries;
  color: string;
  data: { t: number; v: number }[];
  domain: [number, number];
  tele: TelemetryResponse;
  showMarkerLabels: boolean;
}) {
  const refs = tele.reference_lines.filter((r) => r.metric === series.metric);
  const peak = Math.max(...data.map((d) => d.v), ...refs.map((r) => r.value), 1);
  const gid = `g-${series.metric.replace(/\W/g, "")}`;
  return (
    <GlassPanel className="overflow-hidden">
      <PanelHeader
        title={metricLabel(series.metric)}
        description={`${/bytes/i.test(series.unit) ? "bytes per period" : series.unit} · ${data.length.toLocaleString("en-US")} points`}
        actions={
          <div className="flex flex-wrap justify-end gap-1">
            {refs.map((r) => (
              <Pill key={r.label} tone={/target|ceiling|new/i.test(r.label) ? "good" : "warn"} mono>
                {r.label} {metricValue(r.value, series.unit)}
              </Pill>
            ))}
          </div>
        }
      />
      <div className="h-52 px-1 pb-2 pt-2" role="img" aria-label={`${metricLabel(series.metric)} over ${tele.window_days} days`}>
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={data} margin={{ top: 14, right: 18, bottom: 0, left: 0 }}>
            <defs>
              <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={color} stopOpacity={0.45} />
                <stop offset="100%" stopColor={color} stopOpacity={0.02} />
              </linearGradient>
            </defs>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="t"
              type="number"
              scale="time"
              domain={domain}
              allowDataOverflow
              tickFormatter={fmtTick}
              tick={{ fill: "var(--muted-foreground)", fontSize: 11 }}
              axisLine={false}
              tickLine={false}
              minTickGap={48}
            />
            <YAxis domain={[0, peak * 1.12]} width={/bytes/i.test(series.unit) ? 60 : 44} tick={{ fill: "var(--muted-foreground)", fontSize: 11 }} axisLine={false} tickLine={false} tickFormatter={(v: number) => (/bytes/i.test(series.unit) ? metricValue(v, series.unit) : v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(v < 10 ? 1 : 0))} />
            <Tooltip
              content={({ active, payload }) =>
                active && payload?.length ? (
                  <div className="glass glass-strong rounded-lg px-3 py-2 text-xs shadow-lg">
                    <p className="text-muted-foreground">{new Date(payload[0].payload.t).toLocaleString()}</p>
                    <p className="font-mono font-medium tabular-nums">
                      {metricValue(payload[0].payload.v, series.unit)}{/bytes/i.test(series.unit) ? "" : ` ${series.unit}`}
                    </p>
                  </div>
                ) : null
              }
            />
            <Area type="monotone" dataKey="v" stroke={color} strokeWidth={1.5} fill={`url(#${gid})`} dot={false} isAnimationActive={false} />
            {refs.map((r) => (
              <ReferenceLine
                key={r.label}
                y={r.value}
                stroke={/target|ceiling|new/i.test(r.label) ? "var(--success)" : "var(--warning)"}
                strokeDasharray="5 4"
                label={{ value: r.label, position: "insideTopRight", fill: "var(--foreground)", fontSize: 10 }}
              />
            ))}
            {tele.markers.map((m, i) => {
              const x = new Date(m.ts).getTime();
              if (x < domain[0] || x > domain[1]) return null;
              return (
                <ReferenceLine
                  key={`${m.ts}-${i}`}
                  x={x}
                  stroke={m.kind === "changepoint" ? "var(--coral)" : "var(--chart-2)"}
                  strokeDasharray={m.kind === "changepoint" ? "0" : "2 3"}
                  strokeWidth={m.kind === "changepoint" ? 1.5 : 1}
                  label={showMarkerLabels && m.kind === "changepoint" ? { value: m.label, position: "insideTopLeft", fill: "var(--coral)", fontSize: 10 } : undefined}
                />
              );
            })}
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </GlassPanel>
  );
}

function StatsTable({ stats, units }: { stats: Record<string, SeriesStats>; units: Record<string, string> }) {
  const rows = Object.values(stats);
  return (
    <GlassPanel className="overflow-hidden">
      <PanelHeader title="Distribution statistics" description="Computed server-side over the full window" />
      <div className="scroll-thin mt-3 overflow-x-auto">
        <table className="w-full min-w-[720px] text-xs">
          <thead>
            <tr className="border-y text-left uppercase tracking-wider text-muted-foreground">
              {["Metric", "Mean", "P50", "P95", "P99", "P99.9", "Max", "Daily seas.", "Weekly seas.", "Periodic spikes"].map((h, i) => (
                <th key={h} className={`px-3 py-2 font-medium first:pl-5 last:pr-5 ${i > 0 && i < 8 ? "text-right" : ""}`}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {rows.map((s) => (
              <tr key={s.metric} className="border-b last:border-0">
                <td className="px-3 py-2 pl-5 font-sans text-[13px] font-medium">{metricLabel(s.metric)}</td>
                {[s.mean, s.p50, s.p95, s.p99, s.p999, s.max].map((v, i) => (
                  <td key={i} className={`px-3 py-2 text-right ${i === 4 ? "font-semibold text-coral" : ""}`}>
                    {metricValue(v, units[s.metric] ?? (/network|bytes/i.test(s.metric) ? "bytes" : ""))}
                  </td>
                ))}
                <td className="px-3 py-2 text-right">{num(s.daily_seasonal_strength)}</td>
                <td className="px-3 py-2 text-right">{num(s.weekly_seasonal_strength)}</td>
                <td className="px-3 py-2 pr-5 font-sans">
                  {s.has_periodic_spikes ? <Pill tone="lilac">{s.monthly_cycle_detected ? "monthly cycle" : "yes"}</Pill> : <span className="text-muted-foreground">none</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </GlassPanel>
  );
}

function ClassifierCard({ finding, tele }: { finding: FindingDetail; tele: TelemetryResponse }) {
  const a = finding.analysis;
  const cp = tele.changepoints ?? a?.changepoints ?? null;
  return (
    <GlassPanel>
      <PanelHeader title="ML classifier" description={a ? `${a.window_days}-day window · memory metric ${a.has_memory_metric ? "available" : "unavailable"}` : undefined} actions={<WorkloadBadge workload={a?.workload_class ?? finding.workload_class} />} />
      <div className="space-y-3 px-5 pb-4 pt-3 text-sm">
        {a && a.reasons.length > 0 ? (
          <ul className="space-y-1.5">
            {a.reasons.map((r, i) => (
              <li key={i} className="flex gap-2 text-[13px] leading-snug">
                <span className="mt-1.5 size-1.5 shrink-0 rounded-full bg-coral" />
                {r}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-muted-foreground">No classifier reasons were recorded for this finding.</p>
        )}
        {cp && (
          <div className="rounded-lg bg-foreground/5 p-3 text-xs">
            <p className="font-medium">
              PELT changepoints <span className="font-normal text-muted-foreground">({cp.algorithm}, {cp.resample_hours}h resample)</span>
            </p>
            {cp.latest_drop ? (
              <p className="mt-1 text-muted-foreground">
                Latest step-down <span className="font-mono text-foreground">{(cp.latest_drop.relative_change * 100).toFixed(0)}%</span> ({num(cp.latest_drop.mean_before)} → {num(cp.latest_drop.mean_after)}) {relTime(cp.latest_drop.timestamp)}
                {cp.post_change_plateau_mean !== null && <>, plateau at <span className="font-mono text-foreground">{num(cp.post_change_plateau_mean)}</span></>}.
              </p>
            ) : (
              <p className="mt-1 text-muted-foreground">{cp.changepoints.length} changepoint(s) detected; no sustained step-down.</p>
            )}
          </div>
        )}
        {a && a.days_near_zero > 0 && (
          <p className="text-xs text-muted-foreground">
            <span className="font-mono text-foreground">{a.days_near_zero}</span> days near zero utilization.
          </p>
        )}
      </div>
    </GlassPanel>
  );
}

const isGraviton = (t: string) => /^[a-z]+\d+g[a-z]*\./i.test(t);

function RightsizingCard({ finding }: { finding: FindingDetail }) {
  const r = finding.rightsizing;
  if (!r) return null;
  const constraints = Object.entries(r.constraints).filter(([, v]) => v !== null && typeof v !== "object");
  return (
    <GlassPanel>
      <PanelHeader title="Rightsizing recommendation" description={`${r.kind.toUpperCase()} · ${r.region} · ${r.size_steps_down} size step(s) down`} />
      <div className="space-y-4 px-5 pb-4 pt-3">
        <div className="flex flex-wrap items-center gap-3">
          <span className="rounded-lg bg-foreground/5 px-2.5 py-1 font-mono text-sm">{r.current_type}</span>
          <span className="text-muted-foreground">→</span>
          <span className="accent-gradient rounded-lg px-2.5 py-1 font-mono text-sm text-white">{r.target_type}</span>
          <span className="ml-auto text-right">
            <span className="num-display block text-3xl leading-none text-success">{usd(r.monthly_savings_usd, { whole: true })}</span>
            <span className="text-xs text-muted-foreground">saved / mo · {r.savings_pct.toFixed(0)}% · {usd(r.current_monthly_usd, { whole: true })} → {usd(r.target_monthly_usd, { whole: true })}</span>
          </span>
        </div>
        {constraints.length > 0 && (
          <div>
            <p className="mb-1.5 text-xs font-medium text-muted-foreground">Constraints honored</p>
            <dl className="grid gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
              {constraints.map(([k, v]) => (
                <div key={k} className="flex justify-between gap-2 border-b border-dashed py-1">
                  <dt className="text-muted-foreground">{k.replace(/_/g, " ")}</dt>
                  <dd className="font-mono">{String(v)}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}
        {r.alternatives.length > 0 && (
          <div>
            <p className="mb-1.5 text-xs font-medium text-muted-foreground">Alternatives</p>
            <ul className="space-y-1.5">
              {r.alternatives.map((alt) => (
                <li key={alt.target_type} className="flex items-start gap-3 rounded-lg border px-3 py-2 text-xs">
                  <span className="font-mono text-[13px] font-medium">{alt.target_type}</span>
                  {isGraviton(alt.target_type) && <Pill tone="lilac">Graviton · opt-in</Pill>}
                  <span className="min-w-0 flex-1 text-muted-foreground">{alt.reason}</span>
                  <span className="font-mono tabular-nums text-success">{usd(alt.monthly_savings_usd, { whole: true })}/mo</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {r.notes.length > 0 && (
          <ul className="space-y-1 text-xs text-muted-foreground">
            {r.notes.map((n, i) => (
              <li key={i}>· {n}</li>
            ))}
          </ul>
        )}
      </div>
    </GlassPanel>
  );
}

export function TelemetryTab({ finding }: { finding: FindingDetail }) {
  const q = useTelemetry(finding.id);
  const tele = q.data;
  const [range, setRange] = useState<[number, number] | null>(null);

  const prepared = useMemo(
    () => (tele?.series ?? []).map((s) => ({ s, data: s.points.map(([t, v]) => ({ t: new Date(t).getTime(), v })) })),
    [tele],
  );
  const full: [number, number] | null = useMemo(() => {
    const all = prepared.flatMap((p) => (p.data.length ? [p.data[0].t, p.data[p.data.length - 1].t] : []));
    return all.length ? [Math.min(...all), Math.max(...all)] : null;
  }, [prepared]);

  if (q.isPending)
    return (
      <div className="space-y-4">
        <Skeleton className="h-60 rounded-2xl" />
        <Skeleton className="h-60 rounded-2xl" />
      </div>
    );
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} title="Couldn't load telemetry" />;
  if (!tele || prepared.length === 0 || !full)
    return (
      <GlassPanel>
        <EmptyState title="No telemetry for this resource" description="Static resources such as unattached volumes or EIPs have no CloudWatch utilization series." />
      </GlassPanel>
    );

  const domain = range ?? full;
  const overview = prepared[0].data;

  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        {prepared.map(({ s, data }, i) => (
          <MetricChart key={s.metric} series={s} data={data} color={SERIES_COLORS[i % SERIES_COLORS.length]} domain={domain} tele={tele} showMarkerLabels={i === 0} />
        ))}
      </div>

      <GlassPanel className="px-3 pb-2 pt-3">
        <p className="px-2 text-xs text-muted-foreground">
          Drag to zoom all charts · <span className="text-coral">solid</span> = PELT changepoint · <span style={{ color: "var(--chart-2)" }}>dotted</span> = periodic spike
        </p>
        <div className="h-16">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={overview} margin={{ top: 4, right: 18, bottom: 0, left: 0 }}>
              <Area type="monotone" dataKey="v" stroke="var(--muted-foreground)" strokeWidth={1} fill="var(--muted-foreground)" fillOpacity={0.12} dot={false} isAnimationActive={false} />
              <Brush
                dataKey="t"
                height={26}
                stroke="var(--coral)"
                fill="var(--card)"
                travellerWidth={8}
                tickFormatter={fmtTick}
                onChange={(r) => {
                  if (r.startIndex === undefined || r.endIndex === undefined) return;
                  const a = overview[r.startIndex]?.t;
                  const b = overview[r.endIndex]?.t;
                  if (a && b && b > a) setRange(a === full[0] && b === full[1] ? null : [a, b]);
                }}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </GlassPanel>

      <StatsTable stats={tele.stats} units={Object.fromEntries(tele.series.map((x) => [x.metric, x.unit]))} />

      <div className="grid gap-4 xl:grid-cols-2">
        <ClassifierCard finding={finding} tele={tele} />
        <RightsizingCard finding={finding} />
      </div>
    </div>
  );
}
