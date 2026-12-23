"use client";

import { Database, FileUp, Plus, Server, Trash2, Pencil } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { PageHeader } from "@/components/Shell";
import { Badge, Button, Dialog, Empty, ErrorBox, Panel } from "@/components/ui";
import { API_URL, api, type Environment, type Scenario } from "@/lib/api";

function date(value: string) {
  return new Date(value).toLocaleString();
}

export default function Environments() {
  const [envs, setEnvs] = useState<Environment[] | null>(null);
  const [scenarios, setScenarios] = useState<Scenario[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<"create" | "rename" | "delete" | null>(null);
  const [selected, setSelected] = useState<Environment | null>(null);
  const [name, setName] = useState("");

  const load = async () => {
    setError(null);
    try {
      const [e, s] = await Promise.all([api.environments(), api.scenarios()]);
      setEnvs(e);
      setScenarios(s);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };
  useEffect(() => { void load(); }, []);

  const replace = (env: Environment) => setEnvs((old) => old?.map((e) => e.id === env.id ? env : e) ?? [env]);
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true); setError(null);
    try {
      if (dialog === "rename" && selected) replace(await api.renameEnvironment(selected.id, name.trim()));
      else {
        const e = await api.createEnvironment(name.trim());
        setEnvs((old) => [e, ...(old ?? [])]);
      }
      setDialog(null);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const remove = async () => {
    if (!selected || busy) return;
    setBusy(true); setError(null);
    try {
      await api.deleteEnvironment(selected.id);
      setEnvs((old) => old?.filter((e) => e.id !== selected.id) ?? []);
      setDialog(null);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const upload = async (env: Environment, file?: File) => {
    if (!file || busy) return;
    setBusy(true); setError(null);
    try {
      if (file.size > 4_000_000) throw new Error("Choose a JSON capture smaller than 4 MB.");
      const capture: unknown = JSON.parse(await file.text());
      replace(await api.uploadCapture(env.id, capture));
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  return <>
    <PageHeader title="Environments" subtitle="Manage observed telemetry separately from the built-in benchmark scenarios."
      actions={<Button onClick={() => { setError(null); setName("Local checkout sandbox"); setSelected(null); setDialog("create"); }}><Plus className="size-4" /> Add environment</Button>} />
    {error && <div className="mb-4"><ErrorBox error={error} onRetry={load} /></div>}
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
      <div className="flex flex-col gap-4">
        <Panel title="Captured environments" bodyClass="p-0">
          {!envs ? <p className="p-4 text-sm text-muted">Loading environments…</p> :
            envs.length === 0 ? <div className="p-4"><Empty title="No environments yet">Add a sandbox and upload telemetry captured from the running system.</Empty></div> :
            <ul className="divide-y divide-rule">
              {envs.map((env) => <li key={env.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="flex min-w-0 items-start gap-3">
                    <span className="grid size-10 shrink-0 place-items-center rounded-md bg-sunk text-ink-2"><Server className="size-5" /></span>
                    <div className="min-w-0">
                      <h3 className="break-words font-semibold">{env.name}</h3>
                      <div className="mt-1 flex flex-wrap gap-2"><Badge tone={env.capture ? "done" : "neutral"}>{env.capture ? "Capture ready" : "Awaiting capture"}</Badge><Badge>Read-only</Badge></div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button variant="ghost" size="sm" disabled={busy} aria-label={`Rename ${env.name}`} onClick={() => { setError(null); setSelected(env); setName(env.name); setDialog("rename"); }}><Pencil className="size-4" /></Button>
                    <Button variant="ghost" size="sm" disabled={busy} aria-label={`Delete ${env.name}`} onClick={() => { setError(null); setSelected(env); setDialog("delete"); }}><Trash2 className="size-4" /></Button>
                  </div>
                </div>
                {env.capture ? <div className="mt-3 rounded-md border border-rule bg-sunk/40 p-3 text-sm">
                  <div className="flex flex-wrap gap-x-5 gap-y-1"><span><strong>{env.capture.metric_count}</strong> metric series</span><span><strong>{env.capture.log_count}</strong> log records</span></div>
                  <p className="mt-1 break-words text-xs text-muted">Observed: {date(env.capture.window_start)} – {date(env.capture.reported_at)}</p>
                  <p className="mt-1 text-xs text-muted">Validated upload: {date(env.capture.uploaded_at)}</p>
                </div> : <p className="mt-3 text-sm text-muted">No telemetry has been received. Upload a capture before investigating.</p>}
                <details className="mt-3 text-sm text-muted">
                  <summary className="cursor-pointer">Collector endpoint</summary>
                  <code className="mt-1 block break-all rounded bg-sunk p-2 text-xs">POST {API_URL}/api/environments/{env.id}/capture</code>
                </details>
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  <label className={`inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-md border border-rule-strong bg-panel px-3 text-sm font-medium hover:bg-sunk focus-within:ring-2 focus-within:ring-signal ${busy ? "pointer-events-none opacity-50" : ""}`}>
                    <FileUp className="size-4" /> {busy ? "Working…" : env.capture ? "Replace capture" : "Upload capture"}
                    <input className="sr-only" type="file" accept=".json,application/json" disabled={busy} aria-label={`Upload telemetry for ${env.name}`}
                      onChange={(e) => { const file = e.currentTarget.files?.[0]; e.currentTarget.value = ""; void upload(env, file); }} />
                  </label>
                  {env.capture && <Link className="inline-flex h-9 items-center rounded-md bg-signal px-3 text-sm font-medium text-white hover:bg-[#245bd0]" href={`/new?environment=${encodeURIComponent(env.id)}`}>Investigate</Link>}
                </div>
              </li>)}
            </ul>}
        </Panel>
        <Panel title="Built-in simulated environments">
          <div className="flex items-center gap-4">
            <span className="grid size-10 shrink-0 place-items-center rounded-md bg-sunk"><Database className="size-5" /></span>
            <div className="flex-1">
              <p className="font-medium">{scenarios ? `${scenarios.length} benchmark scenarios` : "Benchmark scenarios"}</p>
              <p className="text-sm text-muted">Predefined incident data for reproducible architecture comparisons.</p>
            </div>
            <Link href="/new" className="text-sm font-medium text-signal hover:underline">Investigate</Link>
          </div>
        </Panel>
      </div>
      <Panel title="Connection guide" className="self-start">
        <p className="text-sm text-ink-2">Capture mode accepts actual recorded telemetry from your own checkout sandbox. It does not make outbound requests from the backend.</p>
        <ol className="mt-3 space-y-3 text-sm text-ink-2">
          <li><strong>1.</strong> Add an environment.</li>
          <li><strong>2.</strong> Run a collector against checkout-service and orders-db, then upload its JSON output.</li>
          <li><strong>3.</strong> When the capture is ready, start an investigation using the observed time window.</li>
        </ol>
        <p className="mt-4 rounded-md bg-sunk p-3 text-xs text-muted">This adapter supports the checkout-service → orders-db topology. A ready capture is not a live connection; remediation remains simulated. Do not upload credentials, customer data, or sensitive logs.</p>
      </Panel>
    </div>
    <Dialog open={dialog !== null} onOpenChange={(open) => { if (!open && !busy) setDialog(null); }}
      title={dialog === "delete" ? "Delete environment?" : dialog === "rename" ? "Rename environment" : "Add environment"}>
      {error && <div className="mb-4"><ErrorBox error={error} /></div>}
      {dialog === "delete" ? <div>
        <p className="text-sm text-ink-2">Remove {selected?.name} from the environment list. Previous investigations retain their original evidence.</p>
        <div className="mt-5 flex justify-end gap-2"><Button variant="secondary" onClick={() => setDialog(null)} disabled={busy}>Cancel</Button><Button variant="danger" disabled={busy} onClick={remove}>Delete</Button></div>
      </div> : <form onSubmit={save}>
        <label htmlFor="environment-name" className="text-sm font-medium">Environment name</label>
        <input id="environment-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} autoFocus required
          className="mt-1.5 w-full rounded-md border border-rule-strong bg-panel p-2.5 text-sm focus:border-signal focus:outline-none" />
        <p className="mt-2 text-xs text-muted">Telemetry source: recorded checkout sandbox (JSON upload or collector POST).</p>
        <div className="mt-5 flex justify-end gap-2"><Button type="button" variant="secondary" disabled={busy} onClick={() => setDialog(null)}>Cancel</Button><Button type="submit" disabled={!name.trim() || busy}>{busy ? "Saving…" : "Save environment"}</Button></div>
      </form>}
    </Dialog>
  </>;
}
