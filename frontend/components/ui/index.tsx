"use client";

import * as DialogPrimitive from "@radix-ui/react-dialog";
import * as TabsPrimitive from "@radix-ui/react-tabs";
import { cva, type VariantProps } from "class-variance-authority";
import { AlertTriangle, X } from "lucide-react";
import * as React from "react";
import { cn } from "@/lib/format";

const buttonV = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-md text-sm font-medium transition-colors disabled:opacity-50 disabled:pointer-events-none whitespace-nowrap",
  {
    variants: {
      variant: {
        primary: "bg-signal text-white hover:bg-[#245bd0]",
        secondary: "bg-panel text-ink border border-rule-strong hover:bg-sunk",
        ghost: "text-ink-2 hover:bg-sunk",
        danger: "bg-fail text-white hover:bg-[#a9362e]",
        approve: "bg-done text-white hover:bg-[#127260]",
      },
      size: { sm: "h-8 px-2.5", md: "h-9 px-3.5", lg: "h-11 px-5 text-[15px]" },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

export function Button({ className, variant, size, ...p }: React.ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof buttonV>) {
  return <button className={cn(buttonV({ variant, size }), className)} {...p} />;
}

const toneMap = {
  neutral: "bg-sunk text-ink-2 border-rule",
  signal: "bg-signal-soft text-signal border-[#c4d6fa]",
  run: "bg-run-soft text-[#8a5d06] border-[#efd9a6]",
  done: "bg-done-soft text-done border-[#b5e2d6]",
  fail: "bg-fail-soft text-fail border-[#efc3bf]",
  symptom: "bg-symptom-soft text-symptom border-[#d6cbef]",
} as const;
export type Tone = keyof typeof toneMap;

export function Badge({ tone = "neutral", className, children }: { tone?: Tone; className?: string; children: React.ReactNode }) {
  return <span className={cn("inline-flex items-center gap-1 rounded border px-1.5 py-px text-xs font-medium", toneMap[tone], className)}>{children}</span>;
}

export const statusTone = (s: string): Tone =>
  ({ completed: "done", supported: "done", approved: "done", executed: "done", ok: "done", awaiting_approval: "run", investigating: "run", executing: "run",
     running: "run", queued: "neutral", resuming: "run", failed: "fail", rejected: "fail", error: "fail", denied: "fail", symptom: "symptom",
     inconclusive: "neutral", interrupted: "run", partial: "run", partially_approved: "run", skipped: "neutral" } as Record<string, Tone>)[s] ?? "neutral";

export function Panel({ title, actions, className, children, bodyClass }: { title?: React.ReactNode; actions?: React.ReactNode; className?: string; bodyClass?: string; children: React.ReactNode }) {
  return (
    <section className={cn("rounded-lg border border-rule bg-panel", className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-rule px-4 py-2.5">
          <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
          {actions}
        </header>
      )}
      <div className={cn("p-4", bodyClass)}>{children}</div>
    </section>
  );
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-start gap-3 rounded-lg border border-[#efc3bf] bg-fail-soft p-4 text-sm text-[#7e2a24]">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" />
      <div className="flex-1">{error}</div>
      {onRetry && <Button size="sm" variant="secondary" onClick={onRetry}>Try again</Button>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-rule-strong p-8 text-center">
      <p className="font-medium text-ink">{title}</p>
      {children && <div className="mt-1 text-sm text-muted">{children}</div>}
    </div>
  );
}

export function Meter({ value, tone = "signal" }: { value: number; tone?: "signal" | "done" | "fail" | "run" | "symptom" | "muted" }) {
  const c = { signal: "bg-signal", done: "bg-done", fail: "bg-fail", run: "bg-run", symptom: "bg-symptom", muted: "bg-rule-strong" }[tone];
  return (
    <div className="h-1.5 w-full rounded-full bg-sunk" role="meter" aria-valuenow={Math.round(value * 100)} aria-valuemin={0} aria-valuemax={100}>
      <div className={cn("h-full rounded-full", c)} style={{ width: `${Math.max(2, Math.min(100, value * 100))}%` }} />
    </div>
  );
}

// ------------------------------------------------------------------ tabs
export const Tabs = TabsPrimitive.Root;
export function TabsList({ className, ...p }: React.ComponentProps<typeof TabsPrimitive.List>) {
  return <TabsPrimitive.List className={cn("flex gap-1 border-b border-rule", className)} {...p} />;
}
export function TabsTrigger({ className, ...p }: React.ComponentProps<typeof TabsPrimitive.Trigger>) {
  return (
    <TabsPrimitive.Trigger
      className={cn("-mb-px border-b-2 border-transparent px-3 py-2 text-sm font-medium text-muted hover:text-ink data-[state=active]:border-signal data-[state=active]:text-ink", className)}
      {...p}
    />
  );
}
export const TabsContent = TabsPrimitive.Content;

// ------------------------------------------------------------------ dialog
export function Dialog({ open, onOpenChange, title, description, children, wide }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; description?: string; children: React.ReactNode; wide?: boolean;
}) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-[#14243a]/40" />
        <DialogPrimitive.Content
          className={cn("fixed left-1/2 top-1/2 z-50 max-h-[90vh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-xl border border-rule bg-panel p-6 shadow-[0_20px_60px_-20px_rgb(20_36_58/0.45)]",
            wide ? "max-w-3xl" : "max-w-lg")}
        >
          <div className="mb-4 flex items-start justify-between gap-4">
            <div>
              <DialogPrimitive.Title className="text-lg font-semibold">{title}</DialogPrimitive.Title>
              {description && <DialogPrimitive.Description className="mt-1 text-sm text-muted">{description}</DialogPrimitive.Description>}
            </div>
            <DialogPrimitive.Close className="rounded p-1 text-muted hover:bg-sunk" aria-label="Close"><X className="size-4" /></DialogPrimitive.Close>
          </div>
          {children}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

export function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div>
      <div className="text-xs text-muted">{label}</div>
      <div className="text-xl font-semibold tabular-nums text-ink">{value}</div>
      {hint && <div className="text-xs text-muted">{hint}</div>}
    </div>
  );
}
