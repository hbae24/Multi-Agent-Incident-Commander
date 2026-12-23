"use client";

import { Background, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { Check, Loader2, Pause, X } from "lucide-react";
import { memo, useMemo } from "react";
import type { GraphShape, NodeState } from "@/lib/api";
import { AGENT_LABEL, cn } from "@/lib/format";

const AGENTS = new Set(["code_investigator", "telemetry_investigator", "infrastructure_investigator", "generalist", "planner", "critic"]);

type NodeData = { label: string; state: NodeState; meta?: string; selected: boolean; agent: boolean };

const STATE_STYLE: Record<NodeState, string> = {
  waiting: "border-rule bg-panel text-muted",
  running: "border-run bg-run-soft text-ink node-running",
  completed: "border-done bg-panel text-ink",
  failed: "border-fail bg-fail-soft text-ink",
  interrupted: "border-run bg-run-soft text-ink",
  skipped: "border-rule bg-sunk text-muted opacity-70",
};

const StateIcon = ({ s }: { s: NodeState }) =>
  s === "running" ? <Loader2 className="size-3.5 animate-spin text-run" /> :
  s === "completed" ? <Check className="size-3.5 text-done" /> :
  s === "failed" ? <X className="size-3.5 text-fail" /> :
  s === "interrupted" ? <Pause className="size-3.5 text-run" /> : <span className="size-2 rounded-full bg-rule-strong" />;

const STATE_TEXT: Record<NodeState, string> = { waiting: "waiting", running: "running", completed: "completed", failed: "failed", interrupted: "awaiting human", skipped: "not needed this run" };

const StepNode = memo(({ data }: NodeProps<Node<NodeData>>) => (
  <div className={cn("w-[190px] rounded-lg border-2 px-3 py-2 text-left transition-colors", STATE_STYLE[data.state],
    data.selected && "ring-2 ring-signal ring-offset-2", data.agent ? "border-solid" : "border-dashed")}>
    <Handle type="target" position={Position.Top} />
    <div className="flex items-center justify-between gap-2">
      <span className="truncate text-[13px] font-semibold">{data.label}</span>
      <StateIcon s={data.state} />
    </div>
    <div className="mt-0.5 truncate text-[11px] text-muted">{data.meta || STATE_TEXT[data.state]}</div>
    <Handle type="source" position={Position.Bottom} />
  </div>
));
StepNode.displayName = "StepNode";
const nodeTypes = { step: StepNode };

/** Layered top-down layout from the real LangGraph edges (back edges such as followup → hypotheses ignored for layering). */
function layout(shape: GraphShape) {
  const depth: Record<string, number> = {};
  const out: Record<string, string[]> = {};
  shape.edges.forEach((e) => (out[e.source] ||= []).push(e.target));
  const roots = shape.nodes.filter((n) => !shape.edges.some((e) => e.target === n));
  const queue = roots.map((r) => [r, 0] as [string, number]);
  while (queue.length) {
    const [n, d] = queue.shift()!;
    if (depth[n] !== undefined && depth[n] >= d) continue;
    if (depth[n] !== undefined) continue; // first visit wins: keeps cycles from inflating depth
    depth[n] = d;
    (out[n] || []).forEach((t) => queue.push([t, d + 1]));
  }
  // joins: a node sits below all its parents
  for (let i = 0; i < 4; i++)
    shape.edges.forEach((e) => { if (depth[e.target] !== undefined && depth[e.source] !== undefined && e.target !== "hypotheses" && depth[e.target] <= depth[e.source]) depth[e.target] = depth[e.source] + 1; });
  const rows: Record<number, string[]> = {};
  shape.nodes.forEach((n) => (rows[depth[n] ?? 0] ||= []).push(n));
  const pos: Record<string, { x: number; y: number }> = {};
  Object.entries(rows).forEach(([d, ns]) => {
    ns.forEach((n, i) => { pos[n] = { x: (i - (ns.length - 1) / 2) * 215, y: Number(d) * 84 }; });
  });
  return pos;
}

export function GraphView({ shape, status, selected, onSelect, meta, finished = false }: {
  shape: GraphShape; status: Record<string, NodeState>; selected: string | null; onSelect: (n: string) => void; meta: Record<string, string>; finished?: boolean;
}) {
  const pos = useMemo(() => layout(shape), [shape]);
  const nodes: Node<NodeData>[] = shape.nodes.map((n) => ({
    id: n, type: "step", position: pos[n] ?? { x: 0, y: 0 },
    data: { label: AGENT_LABEL[n] ?? n, state: status[n] ?? (finished ? "skipped" : "waiting"), meta: meta[n], selected: selected === n, agent: AGENTS.has(n) },
  }));
  const edges: Edge[] = shape.edges.map((e, i) => {
    const active = status[e.source] === "completed" && (status[e.target] ?? "waiting") !== "waiting";
    const back = e.source === "followup";
    return {
      id: `${e.source}-${e.target}-${i}`, source: e.source, target: e.target, animated: status[e.target] === "running",
      type: back ? "smoothstep" : "default",
      label: e.conditional ? (e.target === "followup" ? "needs evidence" : "verified") : undefined,
      labelStyle: { fontSize: 10, fill: "#5e7088" }, labelBgStyle: { fill: "#eef2f5" },
      style: { stroke: active ? "#178a72" : "#b4c2d0", strokeWidth: active ? 2 : 1.5, strokeDasharray: e.conditional ? "5 4" : undefined },
      markerEnd: { type: MarkerType.ArrowClosed, color: active ? "#178a72" : "#b4c2d0", width: 16, height: 16 },
    };
  });
  return (
    <div className="relative h-full min-h-[560px] w-full" aria-label="Investigation graph">
      <div className="pointer-events-none absolute bottom-3 left-3 z-10 flex gap-3 rounded bg-panel/90 px-2 py-1 text-[11px] text-muted">
        <span className="flex items-center gap-1"><span className="h-2.5 w-4 rounded-sm border-2 border-ink-2" /> agent (model or heuristic reasoner)</span>
        <span className="flex items-center gap-1"><span className="h-2.5 w-4 rounded-sm border-2 border-dashed border-ink-2" /> deterministic step</span>
      </div>
      <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.12 }}
        nodesDraggable={false} nodesConnectable={false} elementsSelectable panOnScroll={false} zoomOnScroll={false}
        onNodeClick={(_, n) => onSelect(n.id)} proOptions={{ hideAttribution: true }} minZoom={0.4}>
        <Background gap={22} size={1} color="#d3dce5" />
      </ReactFlow>
    </div>
  );
}
