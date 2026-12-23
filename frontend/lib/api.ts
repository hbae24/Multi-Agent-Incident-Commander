// Typed client for the FastAPI backend. Types mirror incident_commander/domain/models.py.

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

export type Architecture = "single_agent" | "multi_agent" | "multi_agent_critic";
export type NodeState = "waiting" | "running" | "completed" | "failed" | "interrupted" | "skipped";
export type HypStatus = "candidate" | "supported" | "rejected" | "symptom" | "inconclusive";

export interface Scenario {
  id: string; title: string; prompt: string; entry_service: string; severity: string; difficulty: string; reported_at: string;
}

export interface Environment {
  id: string; name: string; created_at: string; updated_at: string; capture_id: string | null;
  capture: { uploaded_at: string; window_start: string; reported_at: string; metric_count: number; log_count: number } | null;
}

export interface Evidence {
  id: string; timestamp: string; end_timestamp: string | null; source: string; service: string; type: string;
  content: string; metadata: Record<string, any>; tool_call_id: string; collected_by: string; signal: string;
}

export interface ToolCall {
  id: string; agent: string; tool: string; args: Record<string, any>; started_at: string; duration_ms: number;
  status: "ok" | "error" | "denied" | "budget_exceeded" | "partial"; attempts: number; summary: string; evidence_ids: string[]; error: string | null;
}

export interface ModelCall {
  id: string; agent: string; model: string; purpose: string; started_at: string; duration_ms: number;
  input_tokens: number; output_tokens: number; cost_usd: number | null; status: string; error: string | null;
}

export interface Finding { kind: "observation" | "inference" | "hypothesis" | "recommendation"; statement: string; evidence_ids: string[]; confidence: number }

export interface Hypothesis {
  id: string; category: string; component: string; statement: string; trigger_time: string | null; trigger_end: string | null;
  supporting_evidence: string[]; contradicting_evidence: string[]; proposed_by: string[]; confidence: number; status: HypStatus;
  critic_notes: string[]; explained_by: string | null;
}

export interface SpecialistReport {
  agent: string; question: string; summary: string; findings: Finding[]; hypotheses: Hypothesis[]; tool_calls: number;
  evidence_ids: string[]; duration_ms: number; status: string; errors: string[];
}

export interface CriticVerdict { hypothesis_id: string; verdict: HypStatus; reasons: string[]; checks: Record<string, string>; confidence_after: number }
export interface CriticReport { round: number; verdicts: CriticVerdict[]; distinguishing_questions: string[]; evidence_requests: { agent: string; tool: string; args: any; reason: string }[]; summary: string }

export interface RootCause {
  category: string; root_cause: string; confidence: number; affected_service: string; symptom_onset: string | null;
  causal_chain: { timestamp: string | null; component: string; description: string; evidence_ids: string[] }[];
  supporting_evidence: string[]; rejected_alternatives: { hypothesis_id: string; category: string; component: string; reason: string }[];
  symptoms: string[]; recommended_mitigation: string; recommended_permanent_fix: string; ranked_hypotheses: string[];
}

export interface Action {
  id: string; kind: string; title: string; target: string; params: Record<string, any>; risk: "low" | "medium" | "high";
  requires_approval: boolean; rationale: string; reversible: boolean;
}

export interface Plan {
  summary: string; entry_service: string; focus_services: string[]; window_start: string; window_end: string;
  tasks: { agent: string; question: string; focus_services: string[] }[];
}

export interface NodeRun { node: string; status: string; started_at: string; ended_at: string | null; duration_ms: number | null; summary: string; error: string | null }

export interface InvestigationMeta {
  id: string; scenario_id: string; architecture: Architecture; reasoner: string; title: string; description: string;
  status: "queued" | "investigating" | "awaiting_approval" | "executing" | "completed" | "failed" | "resuming";
  created_at: string; updated_at: string; root_cause: string | null; confidence: number | null; error: string | null;
}

export interface Snapshot {
  meta: InvestigationMeta;
  source?: "capture" | "simulated";
  incident?: { title: string; description: string; reported_at: string; severity: string };
  plan?: Plan; evidence?: Evidence[]; reports?: Record<string, SpecialistReport>;
  symptom?: { onset: string; service: string; signal: string; evidence_ids: string[]; description: string } | null;
  hypotheses?: Hypothesis[]; critic_reports?: CriticReport[]; root_cause?: RootCause | null;
  remediation?: { summary: string; immediate: Action[]; permanent: Action[] } | null;
  approval?: { status: string; approver: string | null; comment: string | null; decisions: { action_id: string; decision: string }[] } | null;
  action_results?: { action_id: string; status: string; output: string; artifact: string | null }[];
  report_markdown?: string; tool_calls?: ToolCall[]; model_calls?: ModelCall[]; node_runs?: NodeRun[]; errors?: string[];
  graph: GraphShape; node_status: Record<string, NodeState>;
  pending_approval: { type: string; actions: Action[] } | null;
  answer_key?: { category: string; label: string; affected_services: string[]; also_accept: string[]; explanation: string; distractors: string[] };
  last_event_seq: number;
}

export interface GraphShape { architecture: Architecture; nodes: string[]; edges: { source: string; target: string; conditional: boolean }[] }

export interface LiveEvent { seq: number; ts: string; kind: string; payload: any }

export interface EvalSummary {
  runs: number; root_cause_accuracy: number; top3_accuracy: number; affected_service_accuracy: number; false_positive_rate: number;
  avg_duration_ms: number; avg_tool_calls: number; avg_model_calls: number; avg_input_tokens: number; avg_output_tokens: number;
  avg_cost_usd: number | null; evidence_key_signal_recall: number | null; evidence_citations_valid: number | null; avg_confidence: number;
  calibration: { brier: number | null; ece: number | null; bins: { range: [number, number]; n: number; confidence: number | null; accuracy: number | null }[] };
  accuracy_by_category: Record<string, number>;
}

export interface EvalRow {
  scenario_id: string; architecture: Architecture; difficulty: string; truth: string; accepted: string[]; predicted: string;
  predicted_service: string; truth_services: string[]; confidence: number; correct: boolean; top3: boolean; service_correct: boolean;
  confident_wrong: boolean; tool_calls: number; model_calls: number; duration_ms: number; critic_rounds: number; ranked: string[];
  evidence_key_signal_recall: number | null; errors: string[]; input_tokens: number; output_tokens: number; cost_usd: number | null;
}

export interface EvalRun {
  id: string; created_at: string; status: "running" | "completed" | "failed"; progress: number; error: string | null;
  config: { architectures: Architecture[]; scenario_ids: string[] | null; repeats: number; reasoner: string; model: string | null };
  results?: { reasoner: string; architectures: Architecture[]; scenarios: string[]; repeats: number; summary: Record<string, EvalSummary>; runs: EvalRow[] } | null;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers || {}) }, cache: "no-store" });
  } catch {
    throw new ApiError(0, `Can't reach the backend at ${API_URL}. Start it with "make backend" or check NEXT_PUBLIC_API_URL.`);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try { const j = await res.json(); detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch { /* not json */ }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  const ct = res.headers.get("content-type") || "";
  return (ct.includes("json") ? res.json() : res.text()) as Promise<T>;
}

export const api = {
  health: () => req<{ status: string; reasoner: string; model: string | null; langsmith: boolean; demo_delay_ms: number }>("/api/health"),
  scenarios: () => req<Scenario[]>("/api/scenarios"),
  environments: () => req<Environment[]>("/api/environments"),
  createEnvironment: (name: string) => req<Environment>("/api/environments", { method: "POST", body: JSON.stringify({ name }) }),
  renameEnvironment: (id: string, name: string) => req<Environment>(`/api/environments/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deleteEnvironment: (id: string) => req<void>(`/api/environments/${id}`, { method: "DELETE" }),
  uploadCapture: (id: string, capture: unknown) => req<Environment>(`/api/environments/${id}/capture`, { method: "POST", body: JSON.stringify(capture) }),
  graph: (a: Architecture) => req<GraphShape>(`/api/graph?architecture=${a}`),
  tools: () => req<{ tools: { name: string; description: string; group: string }[]; toolsets: Record<string, string[]> }>("/api/tools"),
  taxonomy: () => req<{ category: string; label: string }[]>("/api/taxonomy"),
  investigations: () => req<InvestigationMeta[]>("/api/investigations"),
  investigation: (id: string) => req<Snapshot>(`/api/investigations/${id}`),
  start: (body: ({ scenario_id: string; environment_id?: never } | { environment_id: string; scenario_id?: never }) & { architecture: Architecture; description?: string; title?: string }) =>
    req<{ id: string }>("/api/investigations", { method: "POST", body: JSON.stringify(body) }),
  approve: (id: string, body: { decisions: { action_id: string; decision: "approve" | "reject" }[]; approver: string; comment?: string }) =>
    req<{ status: string }>(`/api/investigations/${id}/approval`, { method: "POST", body: JSON.stringify(body) }),
  remove: (id: string) => req<void>(`/api/investigations/${id}`, { method: "DELETE" }),
  evals: () => req<EvalRun[]>("/api/evals"),
  evalRun: (id: string) => req<EvalRun>(`/api/evals/${id}`),
  startEval: (body: { architectures: Architecture[]; scenario_ids?: string[] | null; repeats?: number }) =>
    req<{ id: string }>("/api/evals", { method: "POST", body: JSON.stringify(body) }),
  streamUrl: (id: string, after = 0) => `${API_URL}/api/investigations/${id}/stream?after=${after}`,
  reportUrl: (id: string) => `${API_URL}/api/investigations/${id}/report.md`,
};

