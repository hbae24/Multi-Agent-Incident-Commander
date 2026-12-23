"use client";

import { useEffect, useState } from "react";
import { GraphView } from "@/components/investigation/GraphView";
import { PageHeader } from "@/components/Shell";
import { ErrorBox, Panel, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui";
import { api, type Architecture, type GraphShape } from "@/lib/api";
import { AGENT_LABEL, ARCH_LABEL } from "@/lib/format";

const ROLES: { node: string; kind: "agent" | "code"; text: string }[] = [
  { node: "planner", kind: "agent", text: "Reads the incident report, picks the user-facing entry service, maps its dependency path from the topology and gives each specialist a question." },
  { node: "code_investigator", kind: "agent", text: "Deployments, commits and diffs. Automated diff risk analysis flags retry-policy changes, missing null checks, lock ordering and unbounded caches." },
  { node: "telemetry_investigator", kind: "agent", text: "Metrics, logs and traces. Establishes exactly when and where users started hurting and which span regressed." },
  { node: "infrastructure_investigator", kind: "agent", text: "Postgres, Redis, containers, queues, third-party APIs, DNS and runtime configuration." },
  { node: "aggregate", kind: "code", text: "Deterministic: merges the evidence ledger and finds the user-facing symptom onset. No model needed to sort timestamps." },
  { node: "hypotheses", kind: "agent", text: "Synthesises competing explanations, deliberately including ones that are probably symptoms, so they can be tested." },
  { node: "critic", kind: "agent", text: "Tries to disprove each hypothesis: did it start before the symptom, was it still active, are its expected signals present, is it explained by something earlier? It can reject, re-classify as symptom, or request more evidence (max 2 rounds)." },
  { node: "root_cause", kind: "agent", text: "Chooses among surviving hypotheses, builds the causal chain from timestamped evidence and lists rejected alternatives with reasons." },
  { node: "approval", kind: "code", text: "LangGraph interrupt. State is checkpointed to SQLite; the run waits (even across restarts) until a person decides." },
];

export default function ArchitecturePage() {
  const [arch, setArch] = useState<Architecture>("multi_agent_critic");
  const [shape, setShape] = useState<GraphShape | null>(null);
  const [tools, setTools] = useState<Awaited<ReturnType<typeof api.tools>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.graph(arch).then(setShape).catch((e) => setError(e.message)); }, [arch]);
  useEffect(() => { api.tools().then(setTools).catch((e) => setError(e.message)); }, []);

  const agents = ["code_investigator", "telemetry_investigator", "infrastructure_investigator", "critic"];
  return (
    <>
      <PageHeader title="How it works"
        subtitle="An explicit LangGraph state machine, not a group chat. Independent investigations run in parallel; dependent steps stay sequential; every observation is traceable to the tool call that produced it." />
      {error && <div className="mb-4"><ErrorBox error={error} /></div>}
      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_440px]">
        <Panel title="Graph" bodyClass="p-0">
          <Tabs value={arch} onValueChange={(v) => setArch(v as Architecture)}>
            <TabsList className="px-3">
              {(["multi_agent_critic", "multi_agent", "single_agent"] as Architecture[]).map((a) => <TabsTrigger key={a} value={a}>{ARCH_LABEL[a]}</TabsTrigger>)}
            </TabsList>
            <TabsContent value={arch}>
              <div className="h-[680px]">{shape && <GraphView shape={shape} status={{}} selected={null} onSelect={() => {}} meta={{}} />}</div>
            </TabsContent>
          </Tabs>
        </Panel>
        <Panel title="Responsibilities">
          <ul className="flex flex-col gap-3 text-sm">
            {ROLES.map((r) => (
              <li key={r.node}>
                <div className="font-medium">{AGENT_LABEL[r.node]} <span className="font-normal text-muted">{r.kind === "agent" ? "agent (LLM, or rules when offline)" : "deterministic code"}</span></div>
                <p className="text-ink-2">{r.text}</p>
              </li>
            ))}
          </ul>
        </Panel>
      </div>

      <Panel title="Least-privilege tools" className="mt-5" bodyClass="p-0">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-rule bg-sunk text-left text-xs text-muted">
              <tr><th className="px-4 py-2">Tool</th><th className="px-4 py-2">What it returns</th>{agents.map((a) => <th key={a} className="px-3 py-2 text-center">{AGENT_LABEL[a]}</th>)}</tr>
            </thead>
            <tbody>
              {tools?.tools.map((t) => (
                <tr key={t.name} className="border-b border-rule last:border-0">
                  <td className="px-4 py-2 font-mono text-xs">{t.name}</td>
                  <td className="px-4 py-2 text-ink-2">{t.description}</td>
                  {agents.map((a) => (
                    <td key={a} className="px-3 py-2 text-center">{tools.toolsets[a]?.includes(t.name) ? <span className="text-done" aria-label="allowed">●</span> : <span className="text-rule-strong" aria-label="not allowed">·</span>}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="border-t border-rule px-4 py-2 text-xs text-muted">The critic holds no data tools. It requests evidence, and each request runs with the owning specialist’s toolset. The single-agent baseline gets every tool.</p>
      </Panel>
    </>
  );
}
