"use client";

import { useMemo, useState } from "react";
import { Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Evidence } from "@/lib/api";
import { AGENT_LABEL, cn, hm } from "@/lib/format";
import { Badge } from "@/components/ui";

const MARK_TYPES = new Set(["metric_anomaly", "log_pattern", "trace_hotspot", "deployment", "code_change", "config_change", "db_state",
  "cache_state", "container_event", "dependency_state", "infra_event", "tool_error"]);

const KIND_STYLE: Record<string, { fill: string; label: string }> = {
  metric_anomaly: { fill: "#2f6feb", label: "Metric anomaly" },
  log_pattern: { fill: "#7a5bc7", label: "Log pattern" },
  trace_hotspot: { fill: "#0f7c9a", label: "Trace hotspot" },
  deployment: { fill: "#14243a", label: "Deployment" },
  code_change: { fill: "#14243a", label: "Code change" },
  config_change: { fill: "#c98a12", label: "Config change" },
  infra_event: { fill: "#c98a12", label: "Infra event" },
  container_event: { fill: "#c8443b", label: "Container event" },
  db_state: { fill: "#178a72", label: "Database state" },
  cache_state: { fill: "#178a72", label: "Cache state" },
  dependency_state: { fill: "#178a72", label: "Dependency state" },
  tool_error: { fill: "#c8443b", label: "Missing data" },
};

/**
 * One time axis, one lane per component. The question every incident turns on — "what changed first?" —
 * is answered by reading left to right. The red line marks when users started hurting.
 */
export function EvidenceTimeline({ evidence, start, end, symptomOnset, highlight, rootComponent, onSelect, selected }: {
  evidence: Evidence[]; start: string; end: string; symptomOnset?: string | null; highlight: Set<string>;
  rootComponent?: string; onSelect: (id: string) => void; selected: string | null;
}) {
  const t0 = new Date(start).getTime();
  const t1 = new Date(end).getTime();
  const marks = evidence.filter((e) => MARK_TYPES.has(e.type) && !e.metadata?.background);
  const lanes = useMemo(() => {
    const first: Record<string, number> = {};
    marks.forEach((e) => { const t = new Date(e.timestamp).getTime(); first[e.service] = Math.min(first[e.service] ?? Infinity, t); });
    return Object.keys(first).sort((a, b) => first[a] - first[b]);
  }, [marks]);
  const W = 1000, LANE = 30, LEFT = 170, TOP = 26;
  const H = TOP + lanes.length * LANE + 24;
  const x = (iso: string) => LEFT + ((new Date(iso).getTime() - t0) / Math.max(t1 - t0, 1)) * (W - LEFT - 12);
  const ticks: string[] = [];
  for (let t = Math.ceil(t0 / 600000) * 600000; t <= t1; t += 600000) ticks.push(new Date(t).toISOString());

  if (!lanes.length) return <p className="text-sm text-muted">Evidence appears here as agents collect it.</p>;
  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="min-w-[760px]" role="img" aria-label="Evidence timeline by component">
        {ticks.map((tk) => (
          <g key={tk}>
            <line x1={x(tk)} x2={x(tk)} y1={TOP - 6} y2={H} stroke="#e3e9ef" />
            <text x={x(tk)} y={12} textAnchor="middle" className="fill-[#5e7088] font-mono text-[10px]">{hm(tk)}</text>
          </g>
        ))}
        {lanes.map((svc, i) => (
          <g key={svc}>
            <rect x={0} y={TOP + i * LANE} width={W} height={LANE} fill={svc === rootComponent ? "#e3ecfd" : i % 2 ? "#f6f8fa" : "#ffffff"} />
            <text x={10} y={TOP + i * LANE + 19} className={cn("text-[11.5px]", svc === rootComponent ? "fill-[#2f6feb] font-semibold" : "fill-[#34465e]")}>{svc}</text>
          </g>
        ))}
        {marks.map((e) => {
          const lane = lanes.indexOf(e.service);
          const y = TOP + lane * LANE + LANE / 2;
          const cx = x(e.timestamp);
          const st = KIND_STYLE[e.type] ?? { fill: "#5e7088", label: e.type };
          const hot = highlight.has(e.id);
          const sel = selected === e.id;
          const common = { onClick: () => onSelect(e.id), className: "cursor-pointer", tabIndex: 0, role: "button",
            onKeyDown: (k: React.KeyboardEvent) => { if (k.key === "Enter" || k.key === " ") onSelect(e.id); }, "aria-label": `${hm(e.timestamp)} ${e.content}` };
          if (e.type === "metric_anomaly") {
            const xe = e.end_timestamp ? x(e.end_timestamp) : W - 12;
            return (
              <g key={e.id} {...common}>
                <title>{`${hm(e.timestamp)} ${e.content}`}</title>
                <rect x={cx} y={y - 5} width={Math.max(xe - cx, 4)} height={10} rx={3} fill={st.fill} opacity={hot || sel ? 0.9 : 0.35} />
                <circle cx={cx} cy={y} r={sel ? 6 : 4.5} fill={st.fill} stroke="#fff" strokeWidth={1.5} />
              </g>
            );
          }
          if (e.type === "deployment" || e.type === "code_change") {
            return (
              <g key={e.id} {...common}>
                <title>{`${hm(e.timestamp)} ${e.content}`}</title>
                <rect x={cx - 5} y={y - 5} width={10} height={10} transform={`rotate(45 ${cx} ${y})`} fill={hot ? st.fill : "#fff"} stroke={st.fill} strokeWidth={2} />
              </g>
            );
          }
          return (
            <g key={e.id} {...common}>
              <title>{`${hm(e.timestamp)} ${e.content}`}</title>
              <circle cx={cx} cy={y} r={sel ? 6 : 4.5} fill={hot ? st.fill : "#fff"} stroke={st.fill} strokeWidth={2} />
            </g>
          );
        })}
        {symptomOnset && (
          <g>
            <line x1={x(symptomOnset)} x2={x(symptomOnset)} y1={TOP - 4} y2={H - 14} stroke="#c8443b" strokeWidth={1.5} strokeDasharray="4 3" />
            <text x={x(symptomOnset)} y={H - 3} textAnchor="middle" className="fill-[#c8443b] text-[10.5px] font-medium">users affected {hm(symptomOnset)}</text>
          </g>
        )}
      </svg>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <span className="flex items-center gap-1.5"><span className="h-2 w-5 rounded-sm bg-signal/60" /> anomaly (bar = duration)</span>
        <span className="flex items-center gap-1.5"><span className="size-2.5 rotate-45 border-2 border-ink" /> deploy / code change</span>
        <span className="flex items-center gap-1.5"><span className="size-2.5 rounded-full border-2 border-symptom" /> logs, events, state</span>
        <span className="flex items-center gap-1.5"><span className="size-2.5 rounded-full bg-ink-2" /> filled = cited in root cause</span>
      </div>
    </div>
  );
}

export function EvidenceDetail({ e }: { e: Evidence }) {
  const series: [string, number][] | undefined = e.metadata?.series;
  return (
    <div className="rounded-lg border border-rule bg-sunk p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-mono text-ink-2">{e.id}</span>
        <Badge tone={e.type === "metric_normal" ? "done" : e.type === "tool_error" ? "fail" : "signal"}>{e.type.replace(/_/g, " ")}</Badge>
        <span className="text-muted">{e.service} · {e.source} · {hm(e.timestamp)}{e.end_timestamp ? `–${hm(e.end_timestamp)}` : ""}</span>
      </div>
      <p className="mt-1.5 text-sm">{e.content}</p>
      <p className="mt-1 text-xs text-muted">Collected by {AGENT_LABEL[e.collected_by] ?? e.collected_by} via tool call <span className="font-mono">{e.tool_call_id}</span></p>
      {series && series.length > 2 && (
        <div className="mt-2 h-28">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={series.map(([t, v]) => ({ t: hm(t), v }))} margin={{ top: 4, right: 8, bottom: 0, left: -18 }}>
              <XAxis dataKey="t" tick={{ fontSize: 10, fill: "#5e7088" }} interval="preserveStartEnd" minTickGap={30} />
              <YAxis tick={{ fontSize: 10, fill: "#5e7088" }} width={50} />
              <Tooltip contentStyle={{ fontSize: 12 }} formatter={(v) => [`${v} ${e.metadata?.unit ?? ""}`, e.signal]} />
              <Line type="monotone" dataKey="v" stroke="#2f6feb" dot={false} strokeWidth={1.8} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
      {e.metadata?.diff && <pre className="mt-2 max-h-48 overflow-auto rounded bg-panel p-2 font-mono text-[11.5px] leading-snug">{e.metadata.diff}</pre>}
    </div>
  );
}
