"""Tool execution runtime: least privilege, budgets, retries, fault handling and provenance.

Every tool call goes through ``ToolContext.call``. It enforces:
  * least privilege — an agent can only call tools in its toolset;
  * a per-agent call budget — no runaway loops;
  * retries with backoff for transient failures only;
  * provenance — every Evidence item records the tool call that produced it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from ..domain.models import Evidence, EvidenceType, ToolCallRecord


class ToolError(Exception):
    transient = False


class TransientToolError(ToolError):
    transient = True


class EvidenceDraft(BaseModel):
    timestamp: datetime
    end_timestamp: datetime | None = None
    source: str
    service: str
    type: EvidenceType
    content: str
    metadata: dict[str, Any] = {}
    signal: str = ""


class ToolOutput(BaseModel):
    data: dict[str, Any]
    evidence: list[EvidenceDraft] = []
    summary: str
    partial: bool = False


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[["ToolContext", BaseModel], ToolOutput]
    group: str  # telemetry | git | database | cache | infrastructure | actions


class FaultState:
    """Shared across all agents of one investigation so a 'fails once' fault fails once in total."""

    def __init__(self, faults: dict[str, dict[str, Any]]):
        self._remaining = {k: int(v.get("times", 1)) for k, v in faults.items()}
        self._modes = {k: v["mode"] for k, v in faults.items()}
        self._lock = threading.Lock()

    def take(self, tool: str) -> str | None:
        with self._lock:
            if self._remaining.get(tool, 0) > 0:
                self._remaining[tool] -= 1
                return self._modes[tool]
        return None


class IdAllocator:
    def __init__(self) -> None:
        self._n: dict[str, int] = {}
        self._lock = threading.Lock()

    def seed(self, existing_ids: list[str]) -> None:
        with self._lock:
            for eid in existing_ids:
                prefix, _, num = eid.rpartition("-")
                if num.isdigit():
                    self._n[prefix] = max(self._n.get(prefix, 0), int(num))

    def next(self, prefix: str) -> str:
        with self._lock:
            self._n[prefix] = self._n.get(prefix, 0) + 1
            return f"{prefix}-{self._n[prefix]:03d}"


AGENT_PREFIX = {"code_investigator": "code", "telemetry_investigator": "tel", "infrastructure_investigator": "inf",
                "generalist": "gen", "critic_followup": "fu", "incident_commander": "ic"}


@dataclass
class ToolContext:
    agent: str
    allowed: set[str]
    budget: int
    registry: dict[str, ToolSpec]
    providers: Any
    window_start: datetime
    window_end: datetime
    faults: FaultState
    ids: IdAllocator
    on_event: Callable[[str, dict[str, Any]], None] = lambda kind, payload: None
    delay_s: float = 0.0
    max_attempts: int = 2
    evidence: list[Evidence] = field(default_factory=list)
    records: list[ToolCallRecord] = field(default_factory=list)
    used: int = 0

    @property
    def prefix(self) -> str:
        return AGENT_PREFIX.get(self.agent, self.agent[:4])

    @property
    def remaining(self) -> int:
        return self.budget - self.used

    def call(self, name: str, args: dict[str, Any] | None = None) -> ToolOutput | None:
        """Execute a tool. Returns None (and records why) on denial, budget exhaustion or failure."""
        args = dict(args or {})
        call_id = self.ids.next(f"tc-{self.prefix}")
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()

        def record(status: str, summary: str = "", error: str | None = None, attempts: int = 1, ev: list[str] | None = None):
            rec = ToolCallRecord(id=call_id, agent=self.agent, tool=name, args=args, started_at=started,
                                 duration_ms=int((time.perf_counter() - t0) * 1000), status=status, attempts=attempts,
                                 summary=summary, evidence_ids=ev or [], error=error)
            self.records.append(rec)
            self.on_event("tool_result", rec.model_dump(mode="json"))
            return rec

        if name not in self.allowed or name not in self.registry:
            record("denied", error=f"{self.agent} is not permitted to call {name}")
            return None
        if self.used >= self.budget:
            record("budget_exceeded", error=f"tool budget of {self.budget} calls exhausted")
            return None
        self.used += 1
        spec = self.registry[name]
        try:
            parsed = spec.args_model(**args)
        except ValidationError as e:
            record("error", error=f"invalid arguments: {e.errors()[0]['msg']}")
            return None
        self.on_event("tool_call", {"id": call_id, "agent": self.agent, "tool": name, "args": args})

        attempt, last_err = 0, None
        while attempt < self.max_attempts:
            attempt += 1
            try:
                if self.delay_s:
                    time.sleep(self.delay_s)
                mode = self.faults.take(name)
                if mode == "timeout":
                    raise TransientToolError(f"{name} timed out after 5s")
                if mode == "error":
                    raise ToolError(f"{name} backend unavailable (HTTP 503)")
                out = spec.fn(self, parsed)
                if mode == "partial":
                    out = _truncate(out)
                ev_ids = self._register(out.evidence, call_id)
                record("partial" if out.partial else "ok", summary=out.summary, attempts=attempt, ev=ev_ids)
                out.data["evidence_ids"] = ev_ids
                return out
            except TransientToolError as e:
                last_err = str(e)
                time.sleep(min(0.05 * 2 ** attempt, 0.4))  # small exponential backoff
                continue
            except ToolError as e:
                last_err = str(e)
                break
            except Exception as e:  # tool bug: record, never crash the investigation
                last_err = f"{type(e).__name__}: {e}"
                break
        # Missing data is evidence too: record it so nobody later treats "no data" as "healthy".
        ev = EvidenceDraft(timestamp=self.window_end, source="tooling", service=str(args.get("service") or args.get("name") or args.get("database") or "unknown"),
                           type=EvidenceType.TOOL_ERROR, content=f"{name} failed after {attempt} attempt(s): {last_err}. Data unavailable.",
                           metadata={"tool": name, "args": args}, signal=f"tool_error:{name}")
        ev_ids = self._register([ev], call_id)
        record("error", error=last_err, attempts=attempt, ev=ev_ids)
        return None

    def _register(self, drafts: list[EvidenceDraft], call_id: str) -> list[str]:
        ids = []
        for d in drafts:
            e = Evidence(id=self.ids.next(f"ev-{self.prefix}"), tool_call_id=call_id, collected_by=self.agent, **d.model_dump())
            self.evidence.append(e)
            self.on_event("evidence", e.model_dump(mode="json"))
            ids.append(e.id)
        return ids


def _truncate(out: ToolOutput) -> ToolOutput:
    """Simulate a backend that returns incomplete results (e.g. log search hit a row limit)."""
    keep = max(1, len(out.evidence) // 2)
    out.evidence = out.evidence[:keep]
    out.partial = True
    out.data["truncated"] = True
    out.summary += " [partial result: backend returned truncated data]"
    return out
