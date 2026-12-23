"""LangGraph state and runtime context.

State holds only JSON-compatible data (validated Pydantic models dumped with mode="json"), so
checkpoints are portable and an investigation can resume after a process restart. Long-lived,
non-serialisable services (providers, event sink, LLM client) travel in the *runtime context*,
which LangGraph passes to nodes but never checkpoints.

Compared to one key per specialist (code_findings, telemetry_findings, ...), specialist output lives
in a single ``reports`` map with a merge reducer: parallel branches write disjoint keys, and adding a
specialist does not change the state schema.
"""
from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from ..llm.client import ChatClient
from ..providers.base import Providers
from ..scenarios.builder import Scenario
from ..providers.capture import TelemetryCapture
from ..tools.runtime import FaultState, IdAllocator


def merge_dicts(a: dict | None, b: dict | None) -> dict:
    return {**(a or {}), **(b or {})}


class InvestigationState(TypedDict, total=False):
    incident: dict                                   # Incident
    architecture: str                                # Architecture value
    reasoner: str                                    # "heuristic" | "llm"
    status: str
    plan: dict | None                                # InvestigationPlan
    evidence: Annotated[list[dict], operator.add]    # Evidence ledger (append-only, provenance per item)
    reports: Annotated[dict[str, dict], merge_dicts]  # agent -> SpecialistReport
    symptom: dict | None                             # where/when users started hurting
    hypotheses: list[dict]                           # Hypothesis (current view, replaced each round)
    critic_reports: Annotated[list[dict], operator.add]
    critic_round: int
    pending_requests: list[dict]                     # EvidenceRequest from the critic
    root_cause: dict | None                          # RootCause
    remediation: dict | None                         # Remediation
    approval: dict | None                            # HumanApproval
    action_results: list[dict]                       # ActionResult
    report_markdown: str
    tool_calls: Annotated[list[dict], operator.add]  # ToolCallRecord
    model_calls: Annotated[list[dict], operator.add]  # ModelCallRecord
    node_runs: Annotated[list[dict], operator.add]   # NodeRun
    errors: Annotated[list[str], operator.add]


class EventSink:
    def emit(self, investigation_id: str, kind: str, payload: dict[str, Any]) -> None:  # pragma: no cover - interface
        pass


@dataclass
class Settings:
    delay_s: float = 0.0          # per tool call (demo pacing only; evals use 0)
    node_delay_s: float = 0.0     # per non-specialist node (demo pacing only)
    budgets: dict[str, int] = field(default_factory=lambda: {"code_investigator": 10, "telemetry_investigator": 12,
                                                              "infrastructure_investigator": 16, "generalist": 20, "followup": 4})
    max_critic_rounds: int = 2
    include_approval: bool = True


@dataclass
class InvestigationContext:
    investigation_id: str
    scenario: Scenario | TelemetryCapture
    providers: Providers
    settings: Settings
    sink: EventSink
    faults: FaultState
    ids: IdAllocator
    client: ChatClient | None = None

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        self.sink.emit(self.investigation_id, kind, payload)

