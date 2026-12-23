"use client";

import { Activity, FlaskConical, History, Network, Plus, Server } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { cn } from "@/lib/format";

const NAV = [
  { href: "/new", label: "New investigation", icon: Plus },
  { href: "/environments", label: "Environments", icon: Server },
  { href: "/", label: "Investigations", icon: History },
  { href: "/evals", label: "Benchmark", icon: FlaskConical },
  { href: "/architecture", label: "How it works", icon: Network },
];

export function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [health, setHealth] = useState<{ ok: boolean; reasoner?: string; model?: string | null } | null>(null);
  useEffect(() => {
    let alive = true;
    const check = () => api.health().then((h) => alive && setHealth({ ok: true, reasoner: h.reasoner, model: h.model })).catch(() => alive && setHealth({ ok: false }));
    check();
    const t = setInterval(check, 15000);
    return () => { alive = false; clearInterval(t); };
  }, []);

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-rule bg-panel md:flex">
        <Link href="/" className="flex items-center gap-2.5 px-5 py-5">
          <span className="grid size-8 place-items-center rounded-md bg-ink text-white"><Activity className="size-4" /></span>
          <span className="leading-tight">
            <span className="block text-[15px] font-semibold">Incident Commander</span>
            <span className="block text-xs text-muted">Evidence-backed RCA</span>
          </span>
        </Link>
        <nav className="flex flex-col gap-0.5 px-3" aria-label="Main">
          {NAV.map(({ href, label, icon: Icon }) => {
            const active = href === "/" ? path === "/" || path.startsWith("/investigations") : path.startsWith(href);
            return (
              <Link key={href} href={href} aria-current={active ? "page" : undefined}
                className={cn("flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm", active ? "bg-signal-soft font-medium text-signal" : "text-ink-2 hover:bg-sunk")}>
                <Icon className="size-4" /> {label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-auto border-t border-rule px-5 py-4 text-xs text-muted">
          {health === null ? "Checking backend…" : health.ok ? (
            <>
              <div className="flex items-center gap-1.5"><span className="size-2 rounded-full bg-done" /> Backend connected</div>
              <div className="mt-1">Reasoner: {health.reasoner === "llm" ? health.model : "heuristic (offline)"}</div>
            </>
          ) : (
            <div className="flex items-center gap-1.5 text-fail"><span className="size-2 rounded-full bg-fail" /> Backend unreachable</div>
          )}
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-2 overflow-x-auto border-b border-rule bg-panel px-4 py-2 md:hidden">
          {NAV.map(({ href, label }) => (
            <Link key={href} href={href} className={cn("rounded px-2 py-1 text-sm whitespace-nowrap", path === href ? "bg-signal-soft text-signal" : "text-ink-2")}>{label}</Link>
          ))}
        </header>
        <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 py-6 md:px-8">{children}</main>
      </div>
    </div>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {subtitle && <div className="mt-1 max-w-3xl text-[15px] text-muted">{subtitle}</div>}
      </div>
      {actions && <div className="flex gap-2">{actions}</div>}
    </div>
  );
}

