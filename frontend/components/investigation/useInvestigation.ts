"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Evidence, type LiveEvent, type NodeState, type Snapshot, type ToolCall } from "@/lib/api";

const KINDS = ["investigation_created", "node_started", "node_completed", "node_failed", "node_interrupted", "tool_call", "tool_result",
  "evidence", "model_call", "awaiting_approval", "approval_submitted", "investigation_completed", "investigation_failed"];
const REFRESH_ON = new Set(["node_completed", "node_failed", "node_interrupted", "awaiting_approval", "investigation_completed", "investigation_failed", "approval_submitted"]);

/**
 * Live view of one investigation.
 * The snapshot (LangGraph state from the checkpointer) is authoritative but only changes at node boundaries;
 * the SSE event stream fills in tool calls and evidence as they happen inside a node.
 */
export function useInvestigation(id: string) {
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const lastSeq = useRef(0);
  const esRef = useRef<EventSource | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refresh = useCallback(async () => {
    try {
      const s = await api.investigation(id);
      setSnap(s);
      setError(null);
    } catch (e: any) {
      setError(e.message);
    }
  }, [id]);

  const scheduleRefresh = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(refresh, 250);
  }, [refresh]);

  const connect = useCallback(() => {
    esRef.current?.close();
    const es = new EventSource(api.streamUrl(id, lastSeq.current));
    esRef.current = es;
    es.onopen = () => setConnected(true);
    const onEvent = (msg: MessageEvent) => {
      const ev: LiveEvent = JSON.parse(msg.data);
      if (ev.seq <= lastSeq.current) return;
      lastSeq.current = ev.seq;
      setEvents((prev) => [...prev, ev]);
      if (REFRESH_ON.has(ev.kind)) scheduleRefresh();
    };
    KINDS.forEach((k) => es.addEventListener(k, onEvent as EventListener));
    es.addEventListener("end", () => { es.close(); setConnected(false); refresh(); });
    es.onerror = () => {
      setConnected(false);
      // EventSource reconnects automatically while the server is up; when it gives up, fall back to the snapshot.
      if (es.readyState === EventSource.CLOSED) refresh();
    };
  }, [id, refresh, scheduleRefresh]);

  useEffect(() => {
    lastSeq.current = 0;
    setEvents([]);
    refresh();
    connect();
    return () => { esRef.current?.close(); if (timer.current) clearTimeout(timer.current); };
  }, [id, refresh, connect]);

  const approve = useCallback(async (body: Parameters<typeof api.approve>[1]) => {
    await api.approve(id, body);
    await refresh();
    connect(); // the stream closed when the run paused; reopen it for the resumed execution
  }, [id, refresh, connect]);

  const derived = useMemo(() => {
    const nodeStatus: Record<string, NodeState> = { ...(snap?.node_status ?? {}) };
    const nodeStarted: Record<string, string> = {};
    const tools = new Map<string, ToolCall>();
    const runningTools = new Map<string, { id: string; agent: string; tool: string; args: any }>();
    const evidence = new Map<string, Evidence>();
    for (const t of snap?.tool_calls ?? []) tools.set(t.id, t);
    for (const e of snap?.evidence ?? []) evidence.set(e.id, e);
    for (const ev of events) {
      const p = ev.payload;
      if (ev.kind === "node_started") { nodeStatus[p.node] = "running"; nodeStarted[p.node] = p.started_at; }
      else if (ev.kind === "node_completed") nodeStatus[p.node] = "completed";
      else if (ev.kind === "node_failed") nodeStatus[p.node] = "failed";
      else if (ev.kind === "node_interrupted") nodeStatus[p.node] = "interrupted";
      else if (ev.kind === "tool_call") runningTools.set(p.id, p);
      else if (ev.kind === "tool_result") { tools.set(p.id, p); runningTools.delete(p.id); }
      else if (ev.kind === "evidence") evidence.set(p.id, p);
    }
    if (snap?.meta.status === "completed") for (const n of snap.graph.nodes) if (nodeStatus[n] === "running") nodeStatus[n] = "completed";
    if (snap?.meta.status === "completed") for (const n of snap.graph.nodes) if (!nodeStatus[n] || nodeStatus[n] === "waiting") nodeStatus[n] = "skipped";
    return {
      nodeStatus, nodeStarted,
      toolCalls: [...tools.values()].sort((a, b) => a.started_at.localeCompare(b.started_at)),
      runningTools: [...runningTools.values()],
      evidence: [...evidence.values()].sort((a, b) => a.timestamp.localeCompare(b.timestamp)),
    };
  }, [snap, events]);

  return { snap, events, error, connected, refresh, approve, ...derived };
}
