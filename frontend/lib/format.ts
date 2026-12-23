import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export const cn = (...v: ClassValue[]) => twMerge(clsx(v));

export const ARCH_LABEL: Record<string, string> = {
  single_agent: "Single agent",
  multi_agent: "Multi-agent",
  multi_agent_critic: "Multi-agent + critic",
};

export const AGENT_LABEL: Record<string, string> = {
  intake: "Intake",
  planner: "Incident Commander",
  code_investigator: "Code Investigator",
  telemetry_investigator: "Telemetry Investigator",
  infrastructure_investigator: "Infrastructure Investigator",
  generalist: "Generalist agent",
  aggregate: "Evidence aggregation",
  hypotheses: "Hypothesis generation",
  critic: "Critic",
  followup: "Critic follow-up",
  root_cause: "Root cause",
  remediation: "Remediation",
  approval: "Human approval",
  execute: "Execute (simulated)",
  report: "Report",
  incident_commander: "Incident Commander",
  critic_followup: "Critic follow-up",
};

export const CATEGORY_LABEL: Record<string, string> = {
  db_pool_exhaustion: "DB connection pool exhaustion", memory_leak: "Memory leak", bad_deployment: "Bad deployment",
  redis_degradation: "Redis degradation", rate_limiting: "API rate limiting", db_deadlock: "Database deadlock",
  bad_config: "Incorrect configuration", slow_query: "Slow SQL query", third_party_degradation: "Third-party degradation",
  cache_stampede: "Cache stampede", retry_storm: "Retry storm", cpu_saturation: "CPU saturation", queue_backlog: "Queue backlog",
  dependency_failure: "Dependency failure", network_timeout: "Network timeout", replica_lag: "Replica lag",
  traffic_spike: "Traffic spike", container_crash: "Container crash loop", oom_killed: "OOMKilled", dns_failure: "DNS failure",
  no_fault_found: "No fault found", error: "Run error",
};

export const STATUS_LABEL: Record<string, string> = {
  queued: "Queued", investigating: "Investigating", awaiting_approval: "Needs approval", executing: "Executing",
  resuming: "Resuming", completed: "Resolved", failed: "Failed",
};

export const hm = (iso?: string | null) => (iso ? new Date(iso).toISOString().slice(11, 16) : "--:--");
export const pct = (v?: number | null, digits = 0) => (v == null ? "—" : `${(v * 100).toFixed(digits)}%`);
export const ms = (v?: number | null) => (v == null ? "—" : v < 1000 ? `${Math.round(v)} ms` : `${(v / 1000).toFixed(1)} s`);
export const ago = (iso: string) => {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
};
