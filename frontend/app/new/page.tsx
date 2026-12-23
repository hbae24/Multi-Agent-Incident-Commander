"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { PageHeader } from "@/components/Shell";
import { Badge, Button, ErrorBox, Panel } from "@/components/ui";
import { api, type Architecture, type Scenario } from "@/lib/api";
import { ARCH_LABEL, cn, hm } from "@/lib/format";

const ARCH_HELP: Record<Architecture, string> = {
  multi_agent_critic: "Planner, three parallel specialists, and a critic that tries to disprove every hypothesis before a conclusion. Recommended.",
  multi_agent: "Same specialists, but hypotheses are ranked by evidence strength and timing alone. No critic.",
  single_agent: "One generalist agent with every tool and a single budget, investigating sequentially. The baseline.",
};

export default function NewInvestigation() {
  const router = useRouter();
  const [scenarios, setScenarios] = useState<Scenario[] | null>(null);
  const [selected, setSelected] = useState<string>("");
  const [description, setDescription] = useState("");
  const [arch, setArch] = useState<Architecture>("multi_agent_critic");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.scenarios().then((s) => {
      setScenarios(s);
      setSelected(s[0]?.id ?? "");
      setDescription(s[0]?.prompt ?? "");
    }).catch((e) => setError(e.message));
  }, []);

  const scenario = useMemo(() => scenarios?.find((s) => s.id === selected), [scenarios, selected]);

  const choose = (s: Scenario) => { setSelected(s.id); setDescription(s.prompt); };

  const start = async () => {
    if (!scenario) return;
    setBusy(true);
    setError(null);
    try {
      const { id } = await api.start({ scenario_id: scenario.id, architecture: arch, description: description.trim() || scenario.prompt });
      router.push(`/investigations/${id}`);
    } catch (e: any) {
      setError(e.message);
      setBusy(false);
    }
  };

  return (
    <>
      <PageHeader title="New investigation"
        subtitle="Choose a simulated production environment, describe the symptom the way an on-call engineer would, and start. The agents are never told the answer." />
      {error && <div className="mb-4"><ErrorBox error={error} /></div>}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_420px]">
        <Panel title="Environment" bodyClass="p-0">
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
        </Panel>

        <div className="flex flex-col gap-6 lg:sticky lg:top-6 lg:self-start">
          <Panel title="Incident report">
            <label htmlFor="desc" className="text-sm font-medium">What are users experiencing?</label>
            <textarea id="desc" value={description} onChange={(e) => setDescription(e.target.value)} rows={4} maxLength={2000}
              className="mt-1.5 w-full rounded-md border border-rule-strong bg-panel p-2.5 text-sm focus:border-signal focus:outline-none" />
            {scenario && <p className="mt-1.5 text-xs text-muted">Reported at {hm(scenario.reported_at)} UTC. The planner reads this text to choose where to look.</p>}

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
            <Button size="lg" className="mt-5 w-full" onClick={start} disabled={!scenario || busy}>
              {busy ? "Starting…" : "Start investigation"}
            </Button>
          </Panel>
        </div>
      </div>
    </>
  );
}
