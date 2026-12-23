"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { PageHeader } from "@/components/Shell";
import { Badge, Button, Empty, ErrorBox, Meter, Panel } from "@/components/ui";
import { api, type Architecture, type EvalRun } from "@/lib/api";
import { ago, ARCH_LABEL, CATEGORY_LABEL, cn, ms, pct } from "@/lib/format";

const ARCHS: Architecture[] = ["single_agent", "multi_agent", "multi_agent_critic"];
const COLORS: Record<string, string> = { single_agent: "#9aa9bb", multi_agent: "#5b8def", multi_agent_critic: "#14243a" };

export default function Evals() {
  const [runs, setRuns] = useState<EvalRun[] | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [run, setRun] = useState<EvalRun | null>(null);
  const [archs, setArchs] = useState<Architecture[]>(ARCHS);
  const [repeats, setRepeats] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [reasoner, setReasoner] = useState<string>("");

  const loadList = useCallback(() => api.evals().then((r) => { setRuns(r); setSel((s) => s ?? r.find((x) => x.status === "completed")?.id ?? r[0]?.id ?? null); }).catch((e) => setError(e.message)), []);
  useEffect(() => { loadList(); api.health().then((h) => setReasoner(h.reasoner === "llm" ? h.model ?? "llm" : "heuristic")).catch(() => {}); }, [loadList]);
  useEffect(() => {
    if (!sel) return;
    let alive = true;
    const tick = () => api.evalRun(sel).then((r) => { if (!alive) return; setRun(r); if (r.status === "running") setTimeout(tick, 700); else loadList(); }).catch((e) => setError(e.message));
    tick();
    return () => { alive = false; };
  }, [sel, loadList]);

  const start = async () => {
    try {
      const { id } = await api.startEval({ architectures: archs, repeats });
      await loadList();
      setSel(id);
    } catch (e: any) { setError(e.message); }
  };

  const res = run?.results;
  const chart = useMemo(() => res ? res.architectures.map((a) => ({
    name: ARCH_LABEL[a], "Root cause": res.summary[a].root_cause_accuracy, "Top-3": res.summary[a].top3_accuracy, "Affected service": res.summary[a].affected_service_accuracy,
  })) : [], [res]);
  const calib = useMemo(() => {
    if (!res) return [];
    const bins = res.summary[res.architectures[0]].calibration.bins.map((b) => `${Math.round(b.range[0] * 100)}–${Math.round(b.range[1] * 100)}%`);
    return bins.map((label, i) => ({ label, ideal: (i + 0.5) / bins.length, ...Object.fromEntries(res.architectures.map((a) => [a, res.summary[a].calibration.bins[i].accuracy])) }));
  }, [res]);
  const scenarioRows = useMemo(() => {
    if (!res) return [];
    return res.scenarios.map((sid) => {
      const rs = res.runs.filter((r) => r.scenario_id === sid);
      return { sid, truth: rs[0]?.truth, difficulty: rs[0]?.difficulty, byArch: Object.fromEntries(res.architectures.map((a) => [a, rs.filter((r) => r.architecture === a)])) };
    });
  }, [res]);

  return (
    <>
      <PageHeader title="Benchmark"
        subtitle="17 simulated incidents, each with a hidden root cause and planted distractors. Every architecture investigates every incident with the same tools; results are scored against the answer key. Nothing on this page is estimated." />
      {error && <div className="mb-4"><ErrorBox error={error} /></div>}

      <div className="grid gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
        <div className="flex flex-col gap-5">
          <Panel title="Run the benchmark">
            <fieldset>
              <legend className="text-sm font-medium">Architectures</legend>
              {ARCHS.map((a) => (
                <label key={a} className="mt-1.5 flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={archs.includes(a)} onChange={(e) => setArchs((s) => e.target.checked ? [...s, a] : s.filter((x) => x !== a))} className="accent-[#2f6feb]" />
                  {ARCH_LABEL[a]}
                </label>
              ))}
            </fieldset>
            <label className="mt-3 block text-sm font-medium">Repeats per incident
              <select value={repeats} onChange={(e) => setRepeats(Number(e.target.value))} className="mt-1 block h-9 w-full rounded-md border border-rule-strong bg-panel px-2 text-sm">
                {[1, 2, 3, 5].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
            <p className="mt-2 text-xs text-muted">Reasoner: {reasoner || "…"}. {reasoner === "heuristic" ? "Deterministic, so repeats give identical results." : "Repeats measure run-to-run variance and cost real tokens."}</p>
            <Button className="mt-3 w-full" onClick={start} disabled={!archs.length || run?.status === "running"}>Run {archs.length * 17 * repeats} investigations</Button>
          </Panel>
          <Panel title="Past runs" bodyClass="p-0">
            {runs?.length === 0 && <p className="p-4 text-sm text-muted">No runs yet.</p>}
            <ul className="divide-y divide-rule">
              {runs?.map((r) => (
                <li key={r.id}>
                  <button onClick={() => setSel(r.id)} className={cn("w-full px-4 py-2.5 text-left text-sm hover:bg-sunk", sel === r.id && "bg-signal-soft/60")}>
                    <div className="flex items-center justify-between"><span className="font-medium">{r.config.reasoner === "llm" ? r.config.model : "Heuristic"}</span>
                      <Badge tone={r.status === "completed" ? "done" : r.status === "failed" ? "fail" : "run"}>{r.status === "running" ? pct(r.progress) : r.status}</Badge></div>
                    <div className="text-xs text-muted">{r.config.architectures.length} architectures × {r.config.repeats} · {ago(r.created_at)}</div>
                  </button>
                </li>
              ))}
            </ul>
          </Panel>
        </div>

        <div className="flex min-w-0 flex-col gap-5">
          {!run && <Empty title="Select or start a benchmark run" />}
          {run?.status === "running" && <Panel title="Running"><Meter value={run.progress} /><p className="mt-2 text-sm text-muted">{pct(run.progress)} of investigations finished.</p></Panel>}
          {run?.status === "failed" && <ErrorBox error={`Benchmark failed: ${run.error}`} />}
          {res && (
            <>
              {res.reasoner === "heuristic" && (
                <div className="rounded-lg border border-[#efd9a6] bg-run-soft p-4 text-sm text-[#5c4005]">
                  <p className="font-semibold">How to read these numbers</p>
                  <p className="mt-1">This run used the offline heuristic reasoner. Its rules were written alongside these scenarios, so high scores show the pipeline works end to end, not that the reasoning generalises. The differences between architectures are real outputs of the code. Run with an LLM (set IC_LLM_MODEL) for the actual experiment.</p>
                </div>
              )}
              <Panel title="Architecture comparison">
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="text-left text-xs text-muted">
                      <tr><th className="py-1.5 pr-4">Architecture</th><th className="pr-4">Root cause</th><th className="pr-4">Top-3</th><th className="pr-4">Service</th>
                        <th className="pr-4" title="Wrong answer with confidence ≥ 70%">Confident-wrong</th><th className="pr-4">Key evidence cited</th><th className="pr-4">Tool calls</th>
                        <th className="pr-4">Model calls</th><th className="pr-4">Tokens</th><th className="pr-4">Cost</th><th className="pr-4">Time</th><th className="pr-4" title="Lower is better">Brier</th><th>ECE</th></tr>
                    </thead>
                    <tbody>
                      {res.architectures.map((a) => {
                        const s = res.summary[a];
                        return (
                          <tr key={a} className="border-t border-rule tabular-nums">
                            <td className="py-2 pr-4 font-medium"><span className="mr-2 inline-block size-2.5 rounded-sm" style={{ background: COLORS[a] }} />{ARCH_LABEL[a]}</td>
                            <td className="pr-4 font-semibold">{pct(s.root_cause_accuracy)}</td><td className="pr-4">{pct(s.top3_accuracy)}</td><td className="pr-4">{pct(s.affected_service_accuracy)}</td>
                            <td className="pr-4">{pct(s.false_positive_rate)}</td><td className="pr-4">{pct(s.evidence_key_signal_recall)}</td><td className="pr-4">{s.avg_tool_calls.toFixed(1)}</td>
                            <td className="pr-4">{s.avg_model_calls.toFixed(1)}</td><td className="pr-4">{s.avg_model_calls ? Math.round(s.avg_input_tokens + s.avg_output_tokens).toLocaleString() : "—"}</td>
                            <td className="pr-4">{s.avg_cost_usd == null ? "—" : `$${s.avg_cost_usd.toFixed(4)}`}</td><td className="whitespace-nowrap pr-4">{ms(s.avg_duration_ms)}</td>
                            <td className="pr-4">{s.calibration.brier ?? "—"}</td><td>{s.calibration.ece ?? "—"}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <p className="mt-2 text-xs text-muted">Averages per investigation. “Key evidence cited” is the share of each incident’s known key signals that appear in the cited evidence. Tokens and cost are “—” for the heuristic reasoner (no model calls) or when token prices are not configured.</p>
              </Panel>

              <div className="grid gap-5 xl:grid-cols-2">
                <Panel title="Accuracy">
                  <div className="h-64">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={chart} margin={{ left: -10, right: 8 }}>
                        <CartesianGrid vertical={false} stroke="#e3e9ef" />
                        <XAxis dataKey="name" tick={{ fontSize: 12, fill: "#34465e" }} />
                        <YAxis domain={[0, 1]} tickFormatter={(v) => `${v * 100}%`} tick={{ fontSize: 11, fill: "#5e7088" }} />
                        <Tooltip formatter={(v) => pct(Number(v))} />
                        <Legend wrapperStyle={{ fontSize: 12 }} />
                        <Bar dataKey="Root cause" fill="#14243a" radius={[3, 3, 0, 0]} />
                        <Bar dataKey="Top-3" fill="#5b8def" radius={[3, 3, 0, 0]} />
                        <Bar dataKey="Affected service" fill="#9aa9bb" radius={[3, 3, 0, 0]} />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                </Panel>
                <Panel title="Confidence calibration">
                  <div className="h-64">
                    <ResponsiveContainer width="100%" height="100%">
                      <LineChart data={calib} margin={{ left: -10, right: 8 }}>
                        <CartesianGrid vertical={false} stroke="#e3e9ef" />
                        <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#5e7088" }} />
                        <YAxis domain={[0, 1]} tickFormatter={(v) => `${v * 100}%`} tick={{ fontSize: 11, fill: "#5e7088" }} />
                        <Tooltip formatter={(v) => (v == null ? "no runs" : pct(Number(v)))} />
                        <Legend wrapperStyle={{ fontSize: 12 }} />
                        <Line dataKey="ideal" name="Perfect calibration" stroke="#b4c2d0" strokeDasharray="4 4" dot={false} />
                        {res.architectures.map((a) => <Line key={a} dataKey={a} name={ARCH_LABEL[a]} stroke={COLORS[a]} strokeWidth={2} connectNulls />)}
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                  <p className="text-xs text-muted">Accuracy within each stated-confidence band. Points above the dashed line mean the system was underconfident; below means overconfident.</p>
                </Panel>
              </div>

              <Panel title="Results by incident" bodyClass="p-0">
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead className="border-b border-rule bg-sunk text-left text-xs text-muted">
                      <tr><th className="px-4 py-2">Incident</th><th className="px-4 py-2">Hidden root cause</th>{res.architectures.map((a) => <th key={a} className="px-4 py-2">{ARCH_LABEL[a]}</th>)}</tr>
                    </thead>
                    <tbody>
                      {scenarioRows.map((row) => (
                        <tr key={row.sid} className="border-b border-rule last:border-0 align-top">
                          <td className="px-4 py-2.5 font-mono text-xs">{row.sid}<div className="font-sans text-muted">{row.difficulty}</div></td>
                          <td className="px-4 py-2.5">{CATEGORY_LABEL[row.truth ?? ""] ?? row.truth}</td>
                          {res.architectures.map((a) => {
                            const rs = row.byArch[a] ?? [];
                            const ok = rs.filter((r) => r.correct).length;
                            const wrong = rs.find((r) => !r.correct);
                            return (
                              <td key={a} className="px-4 py-2.5">
                                <span className={cn("font-medium", ok === rs.length ? "text-done" : ok === 0 ? "text-fail" : "text-run")}>
                                  {ok === rs.length ? "Correct" : ok === 0 ? "Wrong" : `${ok}/${rs.length} correct`}
                                </span>
                                {wrong && <div className="text-xs text-muted">said {CATEGORY_LABEL[wrong.predicted] ?? wrong.predicted} ({pct(wrong.confidence)})</div>}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Panel>
            </>
          )}
        </div>
      </div>
    </>
  );
}
