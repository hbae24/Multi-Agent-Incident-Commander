"use client";

import { CheckCircle2, CircleSlash, GitPullRequest, Loader2, ShieldCheck } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type { Action, Evidence, Hypothesis, NodeState, Snapshot, SpecialistReport, ToolCall } from "@/lib/api";
import { AGENT_LABEL, CATEGORY_LABEL, cn, hm, ms, pct } from "@/lib/format";
import { Badge, Button, Dialog, Meter, statusTone } from "@/components/ui";

const SPECIALIST_NODES = new Set(["code_investigator", "telemetry_investigator", "infrastructure_investigator", "generalist"]);

function EvRef({ id, onPick }: { id: string; onPick: (id: string) => void }) {
  return <button onClick={() => onPick(id)} className="rounded bg-sunk px-1 font-mono text-[11px] text-signal hover:bg-signal-soft">{id}</button>;
}

// ------------------------------------------------------------------ inspector
export function Inspector({ node, snap, state, toolCalls, running, evidence, onPickEvidence }: {
  node: string | null; snap: Snapshot; state: NodeState; toolCalls: ToolCall[]; running: { agent: string; tool: string }[];
  evidence: Evidence[]; onPickEvidence: (id: string) => void;
}) {
  if (!node) {
    return <p className="text-sm text-muted">Select a step in the graph to see what it investigated, the tools it called and the evidence it collected.</p>;
  }
  const run = [...(snap.node_runs ?? [])].reverse().find((r) => r.node === node);
  const report: SpecialistReport | undefined = snap.reports?.[node];
  const agentName = node === "followup" ? "critic_followup" : node;
  const mine = toolCalls.filter((t) => t.agent === agentName);
  const ev = evidence.filter((e) => e.collected_by === agentName);
  const live = running.filter((r) => r.agent === agentName);
  const critic = node === "critic" ? snap.critic_reports ?? [] : [];
  const task = snap.plan?.tasks.find((t) => t.agent === node);
  const modelCalls = (snap.model_calls ?? []).filter((m) => m.agent === node || (node === "planner" && m.agent === "incident_commander" && m.purpose === "plan"));

  return (
    <div className="flex flex-col gap-4 text-sm">
      <div>
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-base font-semibold">{AGENT_LABEL[node] ?? node}</h3>
          <Badge tone={statusTone(state)}>{state === "interrupted" ? "awaiting human" : state}</Badge>
        </div>
        {run?.summary && <p className="mt-1 text-ink-2">{run.summary}</p>}
        {run?.duration_ms != null && <p className="mt-0.5 text-xs text-muted">Took {ms(run.duration_ms)}{modelCalls.length ? ` · ${modelCalls.length} model call(s)` : ""}</p>}
        {run?.error && <p className="mt-1 text-fail">{run.error}</p>}
      </div>

      {(task || report?.question) && (
        <div>
          <h4 className="text-xs font-medium text-muted">Question</h4>
          <p>{report?.question ?? task?.question}</p>
        </div>
      )}
      {node === "planner" && snap.plan && (
        <div>
          <h4 className="text-xs font-medium text-muted">Plan</h4>
          <p>{snap.plan.summary}</p>
          <div className="mt-1.5 flex flex-wrap gap-1">{snap.plan.focus_services.map((s) => <Badge key={s}>{s}</Badge>)}</div>
        </div>
      )}

      {(SPECIALIST_NODES.has(node) || node === "followup") && (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Tool calls ({mine.length})</h4>
          <ul className="flex flex-col gap-1">
            {live.map((t, i) => (
              <li key={`live-${i}`} className="flex items-center gap-2 text-run"><Loader2 className="size-3.5 animate-spin" /><span className="font-mono text-xs">{t.tool}</span></li>
            ))}
            {[...mine].reverse().slice(0, 30).map((t) => (
              <li key={t.id} className="rounded border border-rule px-2 py-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs font-medium">{t.tool}<span className="text-muted">({Object.entries(t.args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ")})</span></span>
                  <Badge tone={statusTone(t.status)}>{t.status}{t.attempts > 1 ? ` ×${t.attempts}` : ""}</Badge>
                </div>
                <div className="text-xs text-muted">{t.error ?? t.summary}</div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {report && report.findings.length > 0 && (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Findings</h4>
          <ul className="flex flex-col gap-1.5">
            {report.findings.map((f, i) => (
              <li key={i} className="flex gap-2">
                <Badge tone={f.kind === "observation" ? "signal" : f.kind === "inference" ? "symptom" : "neutral"} className="h-fit shrink-0">{f.kind}</Badge>
                <span>{f.statement} {f.evidence_ids.slice(0, 3).map((id) => <EvRef key={id} id={id} onPick={onPickEvidence} />)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {report && report.hypotheses.length > 0 && (
        <div>
          <h4 className="mb-1 text-xs font-medium text-muted">Local hypotheses</h4>
          {report.hypotheses.slice(0, 5).map((h) => (
            <div key={h.id} className="mb-1.5">
              <div className="flex justify-between text-xs"><span>{CATEGORY_LABEL[h.category]} · {h.component}</span><span className="tabular-nums">{pct(h.confidence)}</span></div>
              <Meter value={h.confidence} tone="muted" />
            </div>
          ))}
        </div>
      )}
      {!report && ev.length > 0 && <p className="text-xs text-muted">{ev.length} evidence items collected so far.</p>}

      {critic.map((c) => (
        <div key={c.round}>
          <h4 className="text-xs font-medium text-muted">Round {c.round}</h4>
          <p>{c.summary}</p>
          {c.distinguishing_questions.map((q, i) => <p key={i} className="mt-1 text-ink-2">{q}</p>)}
          {c.evidence_requests.length > 0 && (
            <ul className="mt-1 list-disc pl-5 text-xs text-muted">
              {c.evidence_requests.map((r, i) => <li key={i}>Asked {AGENT_LABEL[r.agent]} to run <span className="font-mono">{r.tool}</span>: {r.reason}</li>)}
            </ul>
          )}
        </div>
      ))}
      {report?.errors && report.errors.length > 0 && (
        <div className="rounded border border-[#efd9a6] bg-run-soft p-2 text-xs text-[#7a5306]">
          {report.errors.slice(0, 4).map((e, i) => <div key={i}>{e}</div>)}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ hypotheses
const ORDER: Record<string, number> = { supported: 0, inconclusive: 1, candidate: 2, symptom: 3, rejected: 4 };
const STATUS_TEXT: Record<string, string> = { supported: "supported", inconclusive: "inconclusive", candidate: "untested", symptom: "symptom, not cause", rejected: "rejected" };

export function Hypotheses({ hyps, rootId, onPickEvidence, hasCritic }: { hyps: Hypothesis[]; rootId?: string; onPickEvidence: (id: string) => void; hasCritic: boolean }) {
  const sorted = [...hyps].sort((a, b) => (ORDER[a.status] - ORDER[b.status]) || b.confidence - a.confidence);
  if (!sorted.length) return <p className="text-sm text-muted">Hypotheses appear once specialists report.</p>;
  return (
    <div className="flex flex-col gap-3">
      {!hasCritic && <p className="text-sm text-muted">This architecture has no critic: hypotheses are ranked by evidence strength and closeness in time to the symptom, without trying to disprove them.</p>}
      {sorted.map((h) => (
        <article key={h.id} className={cn("rounded-lg border p-3", h.id === rootId ? "border-signal bg-signal-soft/40" : "border-rule")}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">{CATEGORY_LABEL[h.category] ?? h.category}</span>
              <span className="text-sm text-muted">on {h.component}</span>
              {h.id === rootId && <Badge tone="signal">root cause</Badge>}
            </div>
            <div className="flex items-center gap-2">
              <Badge tone={statusTone(h.status)}>{STATUS_TEXT[h.status] ?? h.status}</Badge>
              <span className="w-10 text-right text-sm tabular-nums">{pct(h.confidence)}</span>
            </div>
          </div>
          <div className="mt-1.5"><Meter value={h.confidence} tone={h.status === "rejected" ? "fail" : h.status === "symptom" ? "symptom" : h.status === "supported" ? "done" : "muted"} /></div>
          <p className="mt-2 text-sm text-ink-2">{h.statement}</p>
          <div className="mt-1.5 text-xs text-muted">
            Began {hm(h.trigger_time)}{h.trigger_end ? `, recovered ${hm(h.trigger_end)}` : ""} · proposed by {h.proposed_by.map((p) => AGENT_LABEL[p] ?? p).join(", ") || "—"}
          </div>
          {h.critic_notes.length > 0 && (
            <ul className="mt-2 flex flex-col gap-0.5 border-l-2 border-rule-strong pl-3 text-sm">
              {h.critic_notes.map((n, i) => <li key={i}>{n}</li>)}
            </ul>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-1 text-xs">
            <span className="text-muted">Supporting:</span>{h.supporting_evidence.slice(0, 8).map((id) => <EvRef key={id} id={id} onPick={onPickEvidence} />)}
            {h.contradicting_evidence.length > 0 && <><span className="ml-2 text-fail">Contradicting:</span>{h.contradicting_evidence.map((id) => <EvRef key={id} id={id} onPick={onPickEvidence} />)}</>}
          </div>
        </article>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ report
export function RootCauseReport({ snap, onPickEvidence }: { snap: Snapshot; onPickEvidence: (id: string) => void }) {
  const rc = snap.root_cause;
  const [artifact, setArtifact] = useState<string | null>(null);
  if (!rc) return <p className="text-sm text-muted">The report is written after the critic has finished.</p>;
  const ak = snap.answer_key;
  const correct = ak && (ak.category === rc.category || ak.also_accept.includes(rc.category));
  const actions = [...(snap.remediation?.immediate ?? []), ...(snap.remediation?.permanent ?? [])];
  const result = (id: string) => snap.action_results?.find((r) => r.action_id === id);
  return (
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="min-w-0">
        <p className="text-sm text-muted">Root cause</p>
        <h3 className="text-xl font-semibold">{CATEGORY_LABEL[rc.category]} <span className="font-normal text-muted">on {rc.affected_service}</span></h3>
        <p className="mt-1 max-w-[78ch] text-ink-2">{rc.root_cause}</p>
        <div className="mt-3 flex max-w-sm items-center gap-3"><span className="text-sm">Confidence</span><Meter value={rc.confidence} tone="done" /><span className="font-semibold tabular-nums">{pct(rc.confidence)}</span></div>

        {rc.causal_chain.length > 0 && (
          <>
            <h4 className="mt-6 font-semibold">Causal chain</h4>
            <ol className="mt-2 flex flex-col">
              {rc.causal_chain.map((l, i) => (
                <li key={i} className="relative flex gap-3 pb-3 last:pb-0">
                  {i < rc.causal_chain.length - 1 && <span className="absolute left-[11px] top-6 h-full w-px bg-rule-strong" />}
                  <span className="z-10 grid size-6 shrink-0 place-items-center rounded-full border border-rule-strong bg-panel text-xs font-medium">{i + 1}</span>
                  <div className="min-w-0">
                    <div className="text-sm"><span className="font-mono text-xs text-muted">{hm(l.timestamp)}</span> <span className="font-medium">{l.component}</span></div>
                    <div className="text-sm text-ink-2">{l.description} {l.evidence_ids.map((id) => <EvRef key={id} id={id} onPick={onPickEvidence} />)}</div>
                  </div>
                </li>
              ))}
            </ol>
          </>
        )}

        {rc.symptoms.length > 0 && (
          <>
            <h4 className="mt-6 font-semibold">Symptoms, not causes</h4>
            <ul className="mt-1 list-disc pl-5 text-sm text-ink-2">{rc.symptoms.map((s) => <li key={s}>{s}</li>)}</ul>
          </>
        )}
        {rc.rejected_alternatives.length > 0 && (
          <>
            <h4 className="mt-6 font-semibold">Rejected alternatives</h4>
            <ul className="mt-1 flex flex-col gap-1.5 text-sm">
              {rc.rejected_alternatives.map((r) => (
                <li key={r.hypothesis_id}><span className="font-medium">{CATEGORY_LABEL[r.category]}</span> <span className="text-muted">on {r.component}</span>: {r.reason}</li>
              ))}
            </ul>
          </>
        )}
        <h4 className="mt-6 font-semibold">Remediation</h4>
        <p className="mt-1 text-sm"><span className="font-medium">Immediate:</span> {rc.recommended_mitigation}</p>
        <p className="mt-1 text-sm"><span className="font-medium">Permanent:</span> {rc.recommended_permanent_fix}</p>
        {actions.length > 0 && (
          <ul className="mt-3 flex flex-col gap-2">
            {actions.map((a) => {
              const r = result(a.id);
              return (
                <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-rule px-3 py-2 text-sm">
                  <span className="flex items-center gap-2">
                    {r?.status === "executed" ? <CheckCircle2 className="size-4 text-done" /> : r?.status === "skipped" ? <CircleSlash className="size-4 text-muted" /> : <ShieldCheck className="size-4 text-muted" />}
                    {a.title}
                  </span>
                  <span className="flex items-center gap-2">
                    <Badge tone={a.risk === "high" ? "fail" : a.risk === "medium" ? "run" : "neutral"}>{a.risk} risk</Badge>
                    {r ? <Badge tone={statusTone(r.status)}>{r.status}</Badge> : a.requires_approval ? <Badge>needs approval</Badge> : null}
                    {r?.artifact && <Button size="sm" variant="ghost" onClick={() => setArtifact(r.artifact)}><GitPullRequest className="size-3.5" /> View</Button>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      <aside className="flex flex-col gap-4">
        {ak && (
          <div className={cn("rounded-lg border p-3 text-sm", correct ? "border-[#b5e2d6] bg-done-soft" : "border-[#efc3bf] bg-fail-soft")}>
            <p className="font-semibold">{correct ? "Matches the benchmark answer" : "Does not match the benchmark answer"}</p>
            <p className="mt-1">Hidden ground truth: <span className="font-medium">{ak.label}</span> on {ak.affected_services.join(" / ")}.</p>
            <p className="mt-1 text-ink-2">{ak.explanation}</p>
            {ak.distractors.length > 0 && <p className="mt-1 text-xs text-muted">Planted distractors: {ak.distractors.join("; ")}</p>}
          </div>
        )}
        {snap.approval && (
          <div className="rounded-lg border border-rule p-3 text-sm">
            <p className="font-semibold">Approval</p>
            <p className="mt-1"><Badge tone={statusTone(snap.approval.status)}>{snap.approval.status.replace("_", " ")}</Badge>{snap.approval.approver && <> by {snap.approval.approver}</>}</p>
            {snap.approval.comment && <p className="mt-1 text-ink-2">“{snap.approval.comment}”</p>}
          </div>
        )}
        <div className="rounded-lg border border-rule p-3 text-sm text-ink-2">
          Every remediation action is simulated, even when the evidence is captured from a real system. No infrastructure is changed.
        </div>
      </aside>
      <Dialog open={artifact !== null} onOpenChange={(o) => !o && setArtifact(null)} title="Generated artifact" description="Simulated pull request or issue body" wide>
        <pre className="max-h-[60vh] overflow-auto rounded bg-sunk p-3 font-mono text-xs leading-relaxed">{artifact}</pre>
      </Dialog>
    </div>
  );
}

// ------------------------------------------------------------------ trace
export function TraceView({ snap, toolCalls }: { snap: Snapshot; toolCalls: ToolCall[] }) {
  const runs = snap.node_runs ?? [];
  const mc = snap.model_calls ?? [];
  const tokensIn = mc.reduce((s, m) => s + m.input_tokens, 0);
  const tokensOut = mc.reduce((s, m) => s + m.output_tokens, 0);
  const costs = mc.map((m) => m.cost_usd);
  const cost = mc.length && costs.every((c) => c != null) ? costs.reduce((s, c) => s! + c!, 0) : null;
  const t0 = runs.length ? Math.min(...runs.map((r) => new Date(r.started_at).getTime())) : 0;
  const t1 = runs.length ? Math.max(...runs.map((r) => new Date(r.ended_at ?? r.started_at).getTime())) : 1;
  return (
    <div className="flex flex-col gap-6">
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-5">
        {[["Steps", runs.length], ["Tool calls", toolCalls.length], ["Failed / partial tools", toolCalls.filter((t) => t.status !== "ok").length],
          ["Model calls", mc.length], ["Tokens in / out", mc.length ? `${tokensIn.toLocaleString()} / ${tokensOut.toLocaleString()}` : "—"]].map(([l, v]) => (
          <div key={String(l)}><div className="text-xs text-muted">{l}</div><div className="text-lg font-semibold tabular-nums">{v}</div></div>
        ))}
      </div>
      {!mc.length && <p className="text-sm text-muted">This run used the offline heuristic reasoner, so there are no model calls, tokens or cost. Set IC_LLM_MODEL on the backend to run with an LLM{cost === null ? "" : ""}.</p>}
      {mc.length > 0 && cost === null && <p className="text-sm text-muted">Cost is not shown because token prices are not configured (IC_LLM_INPUT_USD_PER_MTOK / IC_LLM_OUTPUT_USD_PER_MTOK).</p>}

      <div>
        <h4 className="mb-2 font-semibold">Execution order</h4>
        <div className="flex flex-col gap-1">
          {runs.map((r, i) => {
            const s = new Date(r.started_at).getTime(), e = new Date(r.ended_at ?? r.started_at).getTime();
            const left = ((s - t0) / Math.max(t1 - t0, 1)) * 100, width = Math.max(((e - s) / Math.max(t1 - t0, 1)) * 100, 0.6);
            return (
              <div key={i} className="grid grid-cols-[180px_1fr_70px] items-center gap-3 text-sm">
                <span className="truncate">{AGENT_LABEL[r.node] ?? r.node}</span>
                <div className="relative h-4 rounded bg-sunk"><div className={cn("absolute h-4 rounded", r.status === "failed" ? "bg-fail" : "bg-signal/70")} style={{ left: `${left}%`, width: `${width}%` }} title={r.summary} /></div>
                <span className="text-right text-xs tabular-nums text-muted">{ms(r.duration_ms)}</span>
              </div>
            );
          })}
        </div>
        <p className="mt-1 text-xs text-muted">Overlapping bars are specialists running in parallel. Demo pacing adds a small delay per tool call; evaluations run without it.</p>
      </div>

      <div className="overflow-x-auto">
        <h4 className="mb-2 font-semibold">Tool calls</h4>
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted"><tr><th className="py-1 pr-3">Agent</th><th className="pr-3">Tool</th><th className="pr-3">Arguments</th><th className="pr-3">Status</th><th className="pr-3">Evidence</th><th className="pr-3 text-right">Time</th></tr></thead>
          <tbody>
            {toolCalls.map((t) => (
              <tr key={t.id} className="border-t border-rule align-top">
                <td className="py-1.5 pr-3 whitespace-nowrap">{AGENT_LABEL[t.agent] ?? t.agent}</td>
                <td className="pr-3 font-mono text-xs">{t.tool}</td>
                <td className="max-w-xs truncate pr-3 font-mono text-xs text-muted" title={JSON.stringify(t.args)}>{JSON.stringify(t.args)}</td>
                <td className="pr-3"><Badge tone={statusTone(t.status)}>{t.status}{t.attempts > 1 ? ` ×${t.attempts}` : ""}</Badge>{t.error && <div className="text-xs text-fail">{t.error}</div>}</td>
                <td className="pr-3 tabular-nums">{t.evidence_ids.length}</td>
                <td className="pr-3 text-right tabular-nums text-muted">{ms(t.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {mc.length > 0 && (
        <div className="overflow-x-auto">
          <h4 className="mb-2 font-semibold">Model calls</h4>
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted"><tr><th className="py-1 pr-3">Agent</th><th className="pr-3">Purpose</th><th className="pr-3">Model</th><th className="pr-3">Status</th><th className="pr-3 text-right">Tokens in/out</th><th className="pr-3 text-right">Latency</th></tr></thead>
            <tbody>
              {mc.map((m) => (
                <tr key={m.id} className="border-t border-rule">
                  <td className="py-1.5 pr-3">{AGENT_LABEL[m.agent] ?? m.agent}</td><td className="pr-3">{m.purpose}</td><td className="pr-3 font-mono text-xs">{m.model}</td>
                  <td className="pr-3"><Badge tone={statusTone(m.status === "ok" ? "ok" : "error")}>{m.status}</Badge></td>
                  <td className="pr-3 text-right tabular-nums">{m.input_tokens}/{m.output_tokens}</td><td className="pr-3 text-right tabular-nums">{ms(m.duration_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(snap.errors?.length ?? 0) > 0 && (
        <div>
          <h4 className="mb-2 font-semibold">Recovered errors</h4>
          <ul className="list-disc pl-5 text-sm text-ink-2">{snap.errors!.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ approval
export function ApprovalDialog({ open, onOpenChange, actions, onSubmit }: {
  open: boolean; onOpenChange: (o: boolean) => void; actions: Action[];
  onSubmit: (b: { decisions: { action_id: string; decision: "approve" | "reject" }[]; approver: string; comment?: string }) => Promise<void>;
}) {
  const [choice, setChoice] = useState<Record<string, "approve" | "reject">>({});
  const [approver, setApprover] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setChoice(Object.fromEntries(actions.map((a) => [a.id, "approve"]))); }, [actions]);
  const nApprove = useMemo(() => Object.values(choice).filter((c) => c === "approve").length, [choice]);
  const submit = async () => {
    setBusy(true); setErr(null);
    try {
      await onSubmit({ decisions: actions.map((a) => ({ action_id: a.id, decision: choice[a.id] ?? "reject" })), approver: approver.trim() || "on-call engineer", comment: comment.trim() || undefined });
      onOpenChange(false);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange} wide title="Review proposed actions"
      description="The investigation is paused. Nothing changes until you decide. Approved actions are simulated; they do not change infrastructure.">
      <ul className="flex flex-col gap-2">
        {actions.map((a) => (
          <li key={a.id} className="rounded-lg border border-rule p-3">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="font-medium">{a.title}</div>
                <div className="text-sm text-muted">{a.rationale}</div>
                <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
                  <Badge tone={a.risk === "high" ? "fail" : a.risk === "medium" ? "run" : "neutral"}>{a.risk} risk</Badge>
                  <Badge>{a.kind.replace(/_/g, " ")}</Badge><Badge>target: {a.target}</Badge>
                  {a.reversible && <Badge tone="done">reversible</Badge>}
                </div>
              </div>
              <div className="flex rounded-md border border-rule-strong p-0.5" role="radiogroup" aria-label={`Decision for ${a.title}`}>
                {(["approve", "reject"] as const).map((d) => (
                  <button key={d} role="radio" aria-checked={choice[a.id] === d} onClick={() => setChoice((c) => ({ ...c, [a.id]: d }))}
                    className={cn("rounded px-3 py-1 text-sm capitalize", choice[a.id] === d ? (d === "approve" ? "bg-done text-white" : "bg-fail text-white") : "text-ink-2 hover:bg-sunk")}>
                    {d}
                  </button>
                ))}
              </div>
            </div>
          </li>
        ))}
      </ul>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <label className="text-sm">Your name
          <input value={approver} onChange={(e) => setApprover(e.target.value)} placeholder="on-call engineer" maxLength={100}
            className="mt-1 h-9 w-full rounded-md border border-rule-strong px-2.5 text-sm focus:border-signal focus:outline-none" />
        </label>
        <label className="text-sm">Comment (optional)
          <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={1000}
            className="mt-1 h-9 w-full rounded-md border border-rule-strong px-2.5 text-sm focus:border-signal focus:outline-none" />
        </label>
      </div>
      {err && <p className="mt-3 text-sm text-fail">{err}</p>}
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="secondary" onClick={() => onOpenChange(false)}>Decide later</Button>
        <Button variant={nApprove ? "approve" : "danger"} onClick={submit} disabled={busy}>
          {busy ? "Submitting…" : nApprove ? `Approve ${nApprove} of ${actions.length} and resume` : "Reject all and resume"}
        </Button>
      </div>
    </Dialog>
  );
}

