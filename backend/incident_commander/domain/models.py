"""Typed schemas for everything that flows through the system.

Two groups:
  * Investigation models (Incident, Evidence, Hypothesis, RootCause, ...) — what agents produce.
  * Trace models (ToolCallRecord, ModelCallRecord, NodeRun) — what observability records.

All LangGraph state values are stored as JSON-compatible dicts (``model.model_dump(mode="json")``)
so checkpoints are portable, and re-validated into these models at node boundaries.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .taxonomy import RootCauseCategory


class Architecture(str, Enum):
    SINGLE_AGENT = "single_agent"
    MULTI_AGENT = "multi_agent"
    MULTI_AGENT_CRITIC = "multi_agent_critic"


# --------------------------------------------------------------------------- incident & plan

class Incident(BaseModel):
    id: str
    title: str
    description: str
    reported_at: datetime
    severity: Literal["sev1", "sev2", "sev3"] = "sev2"
    scenario_id: str  # which simulated environment backs the tools
    reported_by: str = "on-call"


class SpecialistTask(BaseModel):
    agent: Literal["code_investigator", "telemetry_investigator", "infrastructure_investigator"]
    question: str
    focus_services: list[str]


class InvestigationPlan(BaseModel):
    summary: str
    entry_service: str = Field(description="User-facing service where the symptom is observed")
    focus_services: list[str]
    window_start: datetime
    window_end: datetime
    symptom_keywords: list[str] = []
    tasks: list[SpecialistTask]


# --------------------------------------------------------------------------- evidence

class EvidenceType(str, Enum):
    METRIC_ANOMALY = "metric_anomaly"
    METRIC_NORMAL = "metric_normal"      # negative evidence: "we looked and it was fine"
    LOG_PATTERN = "log_pattern"
    TRACE_HOTSPOT = "trace_hotspot"
    DEPLOYMENT = "deployment"
    CODE_CHANGE = "code_change"
    CONFIG_CHANGE = "config_change"
    DB_STATE = "db_state"
    CACHE_STATE = "cache_state"
    CONTAINER_EVENT = "container_event"
    DEPENDENCY_STATE = "dependency_state"
    INFRA_EVENT = "infra_event"
    TOOL_ERROR = "tool_error"            # missing data is recorded, never silently treated as "normal"


class Evidence(BaseModel):
    """An *observed fact*, created only by a tool call (never by a model)."""
    id: str
    timestamp: datetime = Field(description="When the observed thing happened (e.g. anomaly onset)")
    end_timestamp: datetime | None = Field(None, description="When it recovered, if it did")
    source: str = Field(description="System of record: metrics, logs, traces, deploys, git, database, cache, containers, dependencies, environment")
    service: str
    type: EvidenceType
    content: str = Field(description="One-sentence factual summary")
    metadata: dict[str, Any] = {}
    tool_call_id: str
    collected_by: str
    signal: str = Field("", description="Signal family key, e.g. 'redis.latency_p99_ms' or 'log:deadlock'")


class FindingKind(str, Enum):
    OBSERVATION = "observation"
    INFERENCE = "inference"
    HYPOTHESIS = "hypothesis"
    RECOMMENDATION = "recommendation"


class Finding(BaseModel):
    """A claim made by an agent. Observations must cite evidence; inferences should."""
    kind: FindingKind
    statement: str
    evidence_ids: list[str] = []
    confidence: float = Field(0.5, ge=0, le=1)


# --------------------------------------------------------------------------- hypotheses

class HypothesisStatus(str, Enum):
    CANDIDATE = "candidate"
    SUPPORTED = "supported"
    REJECTED = "rejected"
    SYMPTOM = "symptom"          # real, but explained by an upstream cause
    INCONCLUSIVE = "inconclusive"


class Hypothesis(BaseModel):
    id: str
    category: RootCauseCategory
    component: str = Field(description="Service/component where the cause lives")
    statement: str
    trigger_time: datetime | None = Field(None, description="Onset of the hypothesised cause")
    trigger_end: datetime | None = None
    supporting_evidence: list[str] = []
    contradicting_evidence: list[str] = []
    proposed_by: list[str] = []
    confidence: float = Field(0.5, ge=0, le=1)
    status: HypothesisStatus = HypothesisStatus.CANDIDATE
    critic_notes: list[str] = []
    explained_by: str | None = None  # hypothesis id of the upstream cause, if a symptom

    @field_validator("confidence")
    @classmethod
    def _round(cls, v: float) -> float:
        return round(v, 3)


class SpecialistReport(BaseModel):
    agent: str
    question: str
    summary: str
    findings: list[Finding] = []
    hypotheses: list[Hypothesis] = []
    tool_calls: int = 0
    evidence_ids: list[str] = []
    duration_ms: int = 0
    status: Literal["completed", "failed", "partial"] = "completed"
    errors: list[str] = []


class EvidenceRequest(BaseModel):
    """Critic asks for a specific additional observation, routed to the owning specialist."""
    agent: Literal["code_investigator", "telemetry_investigator", "infrastructure_investigator"]
    tool: str
    args: dict[str, Any] = {}
    reason: str


class CriticVerdict(BaseModel):
    hypothesis_id: str
    verdict: HypothesisStatus
    reasons: list[str]
    checks: dict[str, Literal["pass", "fail", "unknown", "n/a"]] = {}
    confidence_after: float = Field(ge=0, le=1)


class CriticReport(BaseModel):
    round: int
    verdicts: list[CriticVerdict]
    distinguishing_questions: list[str] = []
    evidence_requests: list[EvidenceRequest] = []
    summary: str


# --------------------------------------------------------------------------- conclusion

class CausalLink(BaseModel):
    timestamp: datetime | None
    component: str
    description: str
    evidence_ids: list[str] = []


class RejectedAlternative(BaseModel):
    hypothesis_id: str
    category: RootCauseCategory
    component: str
    reason: str


class RootCause(BaseModel):
    category: RootCauseCategory
    root_cause: str
    confidence: float = Field(ge=0, le=1)
    affected_service: str
    symptom_onset: datetime | None = None
    causal_chain: list[CausalLink]
    supporting_evidence: list[str]
    rejected_alternatives: list[RejectedAlternative] = []
    symptoms: list[str] = Field([], description="Hypotheses re-classified as downstream symptoms")
    recommended_mitigation: str
    recommended_permanent_fix: str
    ranked_hypotheses: list[str] = Field([], description="Hypothesis ids, best first")


class RemediationAction(BaseModel):
    id: str
    kind: Literal["scale_pool", "rollback_deployment", "restart_service", "set_env_var", "scale_service",
                  "enable_feature_flag", "open_pull_request", "create_issue", "failover", "notify_vendor",
                  "throttle_traffic", "kill_query"]
    title: str
    target: str
    params: dict[str, Any] = {}
    risk: Literal["low", "medium", "high"]
    requires_approval: bool
    rationale: str
    reversible: bool = True


class Remediation(BaseModel):
    summary: str
    immediate: list[RemediationAction]
    permanent: list[RemediationAction]


class ApprovalDecision(BaseModel):
    action_id: str
    decision: Literal["approve", "reject"]


class HumanApproval(BaseModel):
    status: Literal["pending", "approved", "partially_approved", "rejected", "not_required"]
    approver: str | None = None
    comment: str | None = None
    decisions: list[ApprovalDecision] = []
    decided_at: datetime | None = None


class ActionResult(BaseModel):
    action_id: str
    status: Literal["executed", "skipped", "failed"]
    output: str
    artifact: str | None = Field(None, description="e.g. a simulated PR diff or issue body")


# --------------------------------------------------------------------------- trace / observability

class ToolCallRecord(BaseModel):
    id: str
    agent: str
    tool: str
    args: dict[str, Any]
    started_at: datetime
    duration_ms: int
    status: Literal["ok", "error", "denied", "budget_exceeded", "partial"]
    attempts: int = 1
    summary: str = ""
    evidence_ids: list[str] = []
    error: str | None = None


class ModelCallRecord(BaseModel):
    id: str
    agent: str
    model: str
    purpose: str
    started_at: datetime
    duration_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    status: Literal["ok", "error", "invalid_output", "retried"] = "ok"
    error: str | None = None


class NodeRun(BaseModel):
    node: str
    status: Literal["running", "completed", "failed", "interrupted", "skipped"]
    started_at: datetime
    ended_at: datetime | None = None
    duration_ms: int | None = None
    summary: str = ""
    error: str | None = None
