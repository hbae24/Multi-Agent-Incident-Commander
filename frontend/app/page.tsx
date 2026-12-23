"use client";

import { Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { PageHeader } from "@/components/Shell";
import { Badge, Button, Empty, ErrorBox, statusTone } from "@/components/ui";
import { api, type InvestigationMeta } from "@/lib/api";
import { ago, ARCH_LABEL, CATEGORY_LABEL, pct, STATUS_LABEL } from "@/lib/format";

export default function Home() {
  const [rows, setRows] = useState<InvestigationMeta[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api.investigations().then((r) => { setRows(r); setError(null); }).catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [load]);

  const remove = async (id: string) => {
    try { await api.remove(id); load(); } catch (e: any) { setError(e.message); }
  };

  return (
    <>
      <PageHeader
        title="Investigations"
        subtitle="Each investigation runs three specialist agents in parallel over logs, metrics, traces, deploys and infrastructure. A critic then tries to disprove their hypotheses before anything reaches you for approval."
        actions={<Link href="/new"><Button>New investigation</Button></Link>}
      />
      {error && <div className="mb-4"><ErrorBox error={error} onRetry={load} /></div>}
      {rows === null && !error && <p className="text-sm text-muted">Loading investigations…</p>}
      {rows?.length === 0 && (
        <Empty title="No investigations yet">
          Pick one of 17 simulated production incidents and watch the agents work. <Link href="/new" className="text-signal underline">Start an investigation</Link>
        </Empty>
      )}
      {rows && rows.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-rule bg-panel">
          <table className="w-full text-sm">
            <thead className="border-b border-rule bg-sunk text-left text-xs text-muted">
              <tr>
                <th className="px-4 py-2 font-medium">Incident</th>
                <th className="px-4 py-2 font-medium">Status</th>
                <th className="px-4 py-2 font-medium">Root cause</th>
                <th className="px-4 py-2 font-medium">Confidence</th>
                <th className="px-4 py-2 font-medium">Architecture</th>
                <th className="px-4 py-2 font-medium">Started</th>
                <th className="px-2 py-2"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="border-b border-rule last:border-0 hover:bg-sunk/60">
                  <td className="px-4 py-3">
                    <Link href={`/investigations/${r.id}`} className="font-medium text-ink hover:text-signal">{r.title}</Link>
                    <div className="max-w-md truncate text-xs text-muted">{r.description}</div>
                  </td>
                  <td className="px-4 py-3"><Badge tone={statusTone(r.status)}>{STATUS_LABEL[r.status] ?? r.status}</Badge></td>
                  <td className="px-4 py-3">{r.root_cause ? CATEGORY_LABEL[r.root_cause] ?? r.root_cause : <span className="text-muted">—</span>}</td>
                  <td className="px-4 py-3 tabular-nums">{pct(r.confidence)}</td>
                  <td className="px-4 py-3 text-ink-2">{ARCH_LABEL[r.architecture]}</td>
                  <td className="px-4 py-3 text-muted">{ago(r.created_at)}</td>
                  <td className="px-2 py-3">
                    {["completed", "failed", "awaiting_approval"].includes(r.status) && (
                      <button onClick={() => remove(r.id)} className="rounded p-1.5 text-muted hover:bg-fail-soft hover:text-fail" aria-label={`Delete ${r.title}`}>
                        <Trash2 className="size-4" />
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
