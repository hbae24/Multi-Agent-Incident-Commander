"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { PageHeader } from "@/components/Shell";
import { Badge, Button, ErrorBox, Panel } from "@/components/ui";
import { api, type Architecture, type Scenario, type Environment } from "@/lib/api";
import { ARCH_LABEL, cn, hm } from "@/lib/format";

const ARCH_HELP: Record<Architecture, string> = {
  multi_agent_critic: "Planner, three parallel specialists, and a critic that tries to disprove every hypothesis before a conclusion. Recommended.",
  multi_agent: "Same specialists, but hypotheses are ranked by evidence strength and timing alone. No critic.",
  single_agent: "One generalist agent with every tool and a single budget, investigating sequentially. The baseline.",
};

export default function NewInvestigation() {
  const router = useRouter();
  const [scenarios, setScenarios] = useState<Scenario[] | null>(null);
  const [envs, setEnvs] = useState<Environment[] | null>(null);
  const [mode, setMode] = useState<"simulated" | "capture">("simulated");
  const [envId, setEnvId] = useState("");
  const [envError, setEnvError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("");
  const [description, setDescription] = useState("");
  const [arch, setArch] = useState<Architecture>("multi_agent_critic");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const target = new URLSearchParams(window.location.search).get("environment");
    if (target) { setMode("capture"); setEnvId(target); }
    api.environments().then((e) => {
      setEnvs(e);
      if (!target) setEnvId(e.find((env) => env.capture)?.id ?? "");
    }).catch((e) => setEnvError(e.message));
    api.scenarios().then((s) => {
      setScenarios(s);
      setSelected(s[0]?.id ?? "");
      if (!target) setDescription(s[0]?.prompt ?? "");
    }).catch((e) => setError(e.message));
  }, []);

  const scenario = useMemo(() => scenarios?.find((s) => s.id === selected), [scenarios, selected]);

  const environment = envs?.find((e) => e.id === envId);
  const changeMode = (next: "simulated" | "capture") => {
    setMode(next);
    setDescription(next === "simulated" ? scenario?.prompt ?? "" : "");
    setError(null);
  };
  const choose = (s: Scenario) => { setSelected(s.id); setDescription(s.prompt); };

  const start = async () => {
    if (mode === "simulated" ? !scenario : !environment?.capture || !description.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const { id } = await api.start(mode === "simulated"
        ? { scenario_id: scenario!.id, architecture: arch, description: description.trim() || scenario!.prompt }
        : { environment_id: environment!.id, architecture: arch, description: description.trim() });
      router.push(`/investigations/${id}`);
    } catch (e: any) {
      setError(e.message);
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader title="New investigation"
        subtitle="Choose a simulated scenario or recorded sandbox environment and describe the observed symptom." />
      {error && <div className="mb-4"><ErrorBox error={error} /></div>}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_420px]">
        <Panel title="Environment" bodyClass="p-0">
          <div className="flex flex-wrap gap-2 border-b border-rule p-3">
            <Button variant={mode === "simulated" ? "primary" : "secondary"} onClick={() => changeMode("simulated")}>Simulated scenarios</Button>
            <Button variant={mode === "capture" ? "primary" : "secondary"} onClick={() => changeMode("capture")}>Captured telemetry</Button>
          </div>
          {mode === "simulated" ? <>
          {!scenarios && !error && <p className="p-4 text-sm text-muted">Loading environments…</p>}
          <ul className="divide-y divide-rule" role="listbox" aria-label="Simulated environments">
            {scenarios?.map((s) => (
              <li key={s.id}>
                <button role="option" aria-selected={s.id === selected} onClick={() => choose(s)}
                  className={cn("flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-sunk", s.id === selected && "bg-signal-soft/60")}>
                  <span className={cn("mt-1.5 size-2.5 shrink-0 rounded-full border-2", s.id === selected ? "border-signal bg-signal" : "border-rule-strong")} />
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{s.title}</span>
                      <Badge tone={s.severity === "sev1" ? "fail" : s.severity === "sev2" ? "run" : "neutral"}>{s.severity}</Badge>
                      <span className="text-xs text-muted">{s.difficulty}</span>
                    </span>
                    <span className="block text-sm text-muted">{s.prompt}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
          </> : <div className="p-4">
            {envError && <ErrorBox error={envError} />}
            {!envs && !envError && <p className="text-sm text-muted">Loading saved environments…</p>}
            {envs?.length === 0 && <p className="text-sm text-muted">No environments registered.</p>}
            <fieldset className="space-y-2">
              <legend className="mb-2 text-sm font-medium">Select an environment</legend>
              {envs?.map((e) => <label key={e.id} className={cn("flex gap-3 rounded-md border p-3", envId === e.id ? "border-signal bg-signal-soft/50" : "border-rule", !e.capture && "opacity-60")}>
                <input type="radio" name="environment" value={e.id} checked={envId === e.id} disabled={!e.capture}
                  onChange={() => setEnvId(e.id)} className="mt-1 accent-[#2f6feb]" />
                <span className="min-w-0"><span className="block break-words font-medium">{e.name}</span>
                  <span className="block text-xs text-muted">{e.capture ? `${e.capture.metric_count} metric series · ${e.capture.log_count} log records` : "Awaiting capture"}</span>
                </span>
              </label>)}
            </fieldset>
            <Link href="/environments" className="mt-4 inline-block text-sm font-medium text-signal hover:underline">Manage environments</Link>
            <p className="mt-3 text-xs text-muted">The latest validated capture is queried read-only. No benchmark answer key is attached; remediation remains simulated.</p>
          </div>}
        </Panel>

        <div className="flex flex-col gap-6 lg:sticky lg:top-6 lg:self-start">
          <Panel title="Incident report">
            <label htmlFor="desc" className="text-sm font-medium">What are users experiencing?</label>
            <textarea id="desc" value={description} onChange={(e) => setDescription(e.target.value)} rows={4} maxLength={2000}
              className="mt-1.5 w-full rounded-md border border-rule-strong bg-panel p-2.5 text-sm focus:border-signal focus:outline-none" />
            {mode === "simulated" && scenario && <p className="mt-1.5 text-xs text-muted">Reported at {hm(scenario.reported_at)} UTC. The planner reads this text to choose where to look.</p>}

            {mode === "capture" && environment?.capture && <p className="mt-1.5 text-xs text-muted">Captured through {new Date(environment.capture.reported_at).toLocaleString()}.</p>}
            <fieldset className="mt-5">
              <legend className="text-sm font-medium">Architecture</legend>
              <div className="mt-2 flex flex-col gap-2">
                {(Object.keys(ARCH_HELP) as Architecture[]).map((a) => (
                  <label key={a} className={cn("flex cursor-pointer gap-3 rounded-md border p-3", arch === a ? "border-signal bg-signal-soft/50" : "border-rule hover:bg-sunk")}>
                    <input type="radio" name="arch" value={a} checked={arch === a} onChange={() => setArch(a)} className="mt-1 accent-[#2f6feb]" />
                    <span>
                      <span className="block text-sm font-medium">{ARCH_LABEL[a]}</span>
                      <span className="block text-xs text-muted">{ARCH_HELP[a]}</span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
            <Button size="lg" className="mt-5 w-full" onClick={start} disabled={busy || (mode === "simulated" ? !scenario : !environment?.capture || !description.trim())}>
              {busy ? "Starting…" : "Start investigation"}
            </Button>
          </Panel>
        </div>
      </div>
    </>
  );
}

