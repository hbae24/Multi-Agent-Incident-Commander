"use client";

import { Download, Loader2, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { EvidenceDetail, EvidenceTimeline } from "@/components/investigation/EvidenceTimeline";
import { GraphView } from "@/components/investigation/GraphView";
import { ApprovalDialog, Hypotheses, Inspector, RootCauseReport, TraceView } from "@/components/investigation/Panels";
import { useInvestigation } from "@/components/investigation/useInvestigation";
import { Badge, Button, ErrorBox, Meter, Panel, statusTone, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui";
import { api } from "@/lib/api";
import { AGENT_LABEL, ARCH_LABEL, CATEGORY_LABEL, hm, pct, STATUS_LABEL } from "@/lib/format";

export default function InvestigationPage() {
  const { id } = useParams<{ id: string }>();
  const inv = useInvestigation(id);
  const { snap, error } = inv;
  const [node, setNode] = useState<string | null>(null);
  const [evId, setEvId] = useState<string | null>(null);
  const [tab, setTab] = useState("timeline");
  const [approvalOpen, setApprovalOpen] = useState(false);
  const promptedFor = useRef<string | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);

  // Open the approval dialog once, the first time the run pauses for a decision.
  useEffect(() => {
    if (snap?.pending_approval && promptedFor.current !== snap.meta.id) {
      promptedFor.current = snap.meta.id;
      setApprovalOpen(true);
    }
  }, [snap?.pending_approval, snap?.meta.id]);

  // Follow the work: select whichever step is currently running until the user picks one.
  const userPicked = useRef(false);
  useEffect(() => {
    if (userPicked.current) return;
    const running = Object.entries(inv.nodeStatus).filter(([, s]) => s === "running").map(([n]) => n);
    if (running.length) setNode(running[running.length - 1]);
  }, [inv.nodeStatus]);

  const meta = useMemo(() => {
    const m: Record<string, string> = {};
    if (!snap) return m;
    for (const n of snap.graph.nodes) {
      const tools = inv.toolCalls.filter((t) => t.agent === (n === "followup" ? "critic_followup" : n)).length;
      const ev = inv.evidence.filter((e) => e.collected_by === n).length;
      if (tools) m[n] = `${tools} tool calls · ${ev} evidence`;
    }
    const lastCritic = snap.critic_reports?.at(-1);
    if (lastCritic) m.critic = `round ${lastCritic.round}: ${lastCritic.verdicts.filter((v) => v.verdict === "rejected").length} rejected`;
    if (snap.hypotheses?.length) m.hypotheses = `${snap.hypotheses.length} candidates`;
    if (snap.root_cause) m.root_cause = `${CATEGORY_LABEL[snap.root_cause.category]} ${pct(snap.root_cause.confidence)}`;
    if (snap.symptom) m.aggregate = `symptom at ${hm(snap.symptom.onset)}`;
    if (snap.pending_approval) m.approval = `${snap.pending_approval.actions.length} actions to review`;
    else if (snap.approval) m.approval = snap.approval.status.replace("_", " ");
    return m;
  }, [snap, inv.toolCalls, inv.evidence]);

  const highlight = useMemo(() => {
    const s = new Set<string>(snap?.root_cause?.supporting_evidence ?? []);
    snap?.root_cause?.causal_chain.forEach((l) => l.evidence_ids.forEach((i) => s.add(i)));
    return s;
  }, [snap?.root_cause]);

  const pickEvidence = (eid: string) => {
    setEvId(eid);
    setTab("timeline");
    setTimeout(() => detailRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 50);
  };

  if (error && !snap) return <ErrorBox error={error} onRetry={inv.refresh} />;
  if (!snap) return <p className="flex items-center gap-2 text-sm text-muted"><Loader2 className="size-4 animate-spin" /> Loading investigation…</p>;

  const m = snap.meta;
  const rc = snap.root_cause;
  const running = ["queued", "investigating", "executing", "resuming"].includes(m.status);
  const selectedEv = inv.evidence.find((e) => e.id === evId);
  const start = snap.plan?.window_start ?? inv.evidence[0]?.timestamp;
  const end = snap.plan?.window_end ?? snap.incident?.reported_at;

  return (
    <>
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <Link href="/" className="text-sm text-muted hover:text-signal">Investigations</Link>
          <h1 className="mt-0.5 text-2xl font-semibold tracking-tight">{m.title}</h1>
          <p className="mt-1 max-w-3xl text-ink-2">{m.description}</p>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={statusTone(m.status)}>{running && <Loader2 className="size-3 animate-spin" />}{STATUS_LABEL[m.status] ?? m.status}</Badge>
            <Badge>{ARCH_LABEL[m.architecture]}</Badge>
            <Badge tone={snap.source === "capture" ? "signal" : "neutral"}>{snap.source === "capture" ? "Captured telemetry" : "Simulated scenario"}</Badge>
            <Badge>{m.reasoner === "llm" ? "LLM reasoner" : "Heuristic reasoner"}</Badge>
            {snap.incident && <span className="text-muted">Reported {hm(snap.incident.reported_at)} UTC · {snap.incident.severity}</span>}
            {running && <span className="text-xs text-muted">{inv.connected ? "Live" : "Reconnecting…"}</span>}
          </div>
        </div>
        <div className="flex gap-2">
          {snap.pending_approval && <Button variant="approve" onClick={() => setApprovalOpen(true)}><ShieldAlert className="size-4" /> Review actions</Button>}
          {snap.report_markdown && <a href={api.reportUrl(m.id)} download={`${m.id}.md`}><Button variant="secondary"><Download className="size-4" /> Report (.md)</Button></a>}
        </div>
      </div>

      {m.status === "failed" && <div className="mb-4"><ErrorBox error={`The investigation stopped: ${m.error ?? "unknown error"}. Partial results are shown below.`} /></div>}

      {rc && (
        <div className="mb-5 flex flex-wrap items-center gap-x-8 gap-y-3 rounded-lg border border-signal/40 bg-panel px-5 py-4">
          <div className="min-w-0 flex-1">
            <div className="text-sm text-muted">Most likely root cause</div>
            <div className="text-lg font-semibold">{CATEGORY_LABEL[rc.category]} <span className="font-normal text-muted">on {rc.affected_service}</span></div>
          </div>
          <div className="w-48"><div className="mb-1 flex justify-between text-sm"><span className="text-muted">Confidence</span><span className="font-semibold tabular-nums">{pct(rc.confidence)}</span></div><Meter value={rc.confidence} tone="done" /></div>
          {rc.symptom_onset && <div className="text-sm"><div className="text-muted">Users affected from</div><div className="font-semibold">{hm(rc.symptom_onset)} UTC</div></div>}
          <Button variant="secondary" onClick={() => setTab("report")}>Read the analysis</Button>
        </div>
      )}
      {snap.pending_approval && !approvalOpen && (
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[#efd9a6] bg-run-soft px-4 py-3 text-sm">
          <span><span className="font-semibold">Waiting for your decision.</span> {snap.pending_approval.actions.length} proposed action(s) need approval before anything is executed.</span>
          <Button size="sm" variant="approve" onClick={() => setApprovalOpen(true)}>Review actions</Button>
        </div>
      )}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_400px]">
        <Panel title="Investigation graph" bodyClass="p-0" actions={<span className="text-xs text-muted">Live LangGraph execution · click a step</span>}>
          <div className="h-[720px]">
            <GraphView shape={snap.graph} status={inv.nodeStatus} finished={m.status === "completed"} selected={node} meta={meta} onSelect={(n) => { userPicked.current = true; setNode(n); }} />
          </div>
        </Panel>
        <Panel title={node ? "Step details" : "Activity"} className="xl:max-h-[778px] xl:overflow-y-auto"
          actions={node && <button className="text-xs text-signal hover:underline" onClick={() => { userPicked.current = false; setNode(null); }}>Follow live</button>}>
          {node ? (
            <Inspector node={node} snap={snap} state={inv.nodeStatus[node] ?? "waiting"} toolCalls={inv.toolCalls} running={inv.runningTools}
              evidence={inv.evidence} onPickEvidence={pickEvidence} />
          ) : (
            <ul className="flex flex-col gap-1.5 text-sm">
              {inv.toolCalls.length === 0 && <li className="text-muted">Waiting for the first tool call…</li>}
              {[...inv.toolCalls].reverse().slice(0, 25).map((t) => (
                <li key={t.id} className="flex items-start justify-between gap-2">
                  <span><span className="text-muted">{AGENT_LABEL[t.agent] ?? t.agent}</span> <span className="font-mono text-xs">{t.tool}</span><br /><span className="text-xs text-ink-2">{t.summary || t.error}</span></span>
                  <Badge tone={statusTone(t.status)}>{t.status}</Badge>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>

      <Tabs value={tab} onValueChange={setTab} className="mt-6">
        <TabsList>
          <TabsTrigger value="timeline">Evidence timeline ({inv.evidence.length})</TabsTrigger>
          <TabsTrigger value="hypotheses">Hypotheses ({snap.hypotheses?.length ?? 0})</TabsTrigger>
          <TabsTrigger value="report" disabled={!rc}>Root cause analysis</TabsTrigger>
          <TabsTrigger value="trace">Trace</TabsTrigger>
        </TabsList>
        <div className="rounded-b-lg border border-t-0 border-rule bg-panel p-5">
          <TabsContent value="timeline">
            {start && end ? (
              <EvidenceTimeline evidence={inv.evidence} start={start} end={end} symptomOnset={snap.symptom?.onset} highlight={highlight}
                rootComponent={rc?.affected_service} onSelect={setEvId} selected={evId} />
            ) : <p className="text-sm text-muted">The timeline appears once the plan is ready.</p>}
            <div ref={detailRef} className="mt-4">
              {selectedEv ? <EvidenceDetail e={selectedEv} /> : <p className="text-sm text-muted">Select a marker to see the underlying evidence, which tool produced it, and the raw series.</p>}
            </div>
          </TabsContent>
          <TabsContent value="hypotheses">
            <Hypotheses hyps={snap.hypotheses ?? []} rootId={rc && rc.category !== "no_fault_found" ? rc.ranked_hypotheses[0] : undefined} onPickEvidence={pickEvidence} hasCritic={m.architecture === "multi_agent_critic"} />
          </TabsContent>
          <TabsContent value="report"><RootCauseReport snap={snap} onPickEvidence={pickEvidence} /></TabsContent>
          <TabsContent value="trace"><TraceView snap={snap} toolCalls={inv.toolCalls} /></TabsContent>
        </div>
      </Tabs>

      {snap.pending_approval && (
        <ApprovalDialog open={approvalOpen} onOpenChange={setApprovalOpen} actions={snap.pending_approval.actions} onSubmit={inv.approve} />
      )}
    </>
  );
}

