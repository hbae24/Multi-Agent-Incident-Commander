"""LLM-backed agents.

Design rules enforced here (not just requested in prompts):
  * Agents gather evidence only through their least-privilege toolset, within a call budget.
  * All outputs are Pydantic-validated; one corrective retry, then fall back to the heuristic reasoner.
  * Evidence citations are checked against the ledger. Uncited observations are dropped, so a model
    cannot invent an observation and have it survive into the report.
  * Trigger times are derived from cited evidence timestamps, never from the model's prose.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from ..domain.models import (CriticReport, CriticVerdict, Evidence, EvidenceRequest, EvidenceType as ET, Finding, FindingKind,
                             Hypothesis, HypothesisStatus as HS, Incident, InvestigationPlan, ModelCallRecord, SpecialistReport,
                             SpecialistTask)
from ..domain.taxonomy import RootCauseCategory
from ..llm.client import ChatClient, ChatResult, cost_usd
from ..scenarios.builder import TOPOLOGY
from ..tools.catalog import REGISTRY, TOOL_OWNER
from ..tools.runtime import ToolContext
from .heuristic import QUESTIONS, plan_heuristic
from .reasoning import TOL, merge_hypotheses

EVIDENCE_RULES = """Rules:
- Gather evidence ONLY with your tools. Every observation you report must cite evidence ids (e.g. ev-tel-004) returned by tools.
- Distinguish: observation (a fact from a tool), inference (what the facts imply), hypothesis (a candidate cause), recommendation.
- Reason about time: a cause must begin before the symptom. Correlation is not causation; deploys near an outage are not automatically guilty.
- Missing data (tool errors) is unknown, not healthy.
- Be economical: you have a limited tool budget. Stop when you have enough evidence."""

ROLE_PROMPTS = {
    "telemetry_investigator": "You are the Telemetry Investigator in an incident-response team. You analyse metrics, logs and distributed traces to establish exactly when and where degradation began.",
    "infrastructure_investigator": "You are the Infrastructure Investigator. You examine databases, Redis, containers, queues, third-party dependencies, DNS and runtime configuration.",
    "code_investigator": "You are the Code Investigator. You examine deployments, commits and diffs to decide whether a change could have caused the incident and when it went live.",
    "generalist": "You are a single SRE agent investigating a production incident end-to-end with access to all observability tools.",
}


class HypothesisDraft(BaseModel):
    category: RootCauseCategory
    component: str = Field(description="Service/component where the cause lives (from the topology)")
    statement: str
    supporting_evidence: list[str]
    contradicting_evidence: list[str] = []
    confidence: float = Field(ge=0, le=1)


class SpecialistOutput(BaseModel):
    summary: str
    findings: list[Finding]
    hypotheses: list[HypothesisDraft]


class HypothesisSet(BaseModel):
    hypotheses: list[HypothesisDraft]


class PlanDraft(BaseModel):
    summary: str
    entry_service: str
    focus_services: list[str]
    symptom_keywords: list[str] = []
    questions: dict[str, str] = Field(default_factory=dict, description="agent name -> question for that specialist")


class LLMVerdict(BaseModel):
    hypothesis_id: str
    verdict: Literal["supported", "rejected", "symptom", "inconclusive"]
    explained_by: str | None = None
    reasons: list[str]
    confidence: float = Field(ge=0, le=1)


class CriticOutput(BaseModel):
    verdicts: list[LLMVerdict]
    distinguishing_questions: list[str] = []
    evidence_requests: list[EvidenceRequest] = []
    summary: str


class RootCauseChoice(BaseModel):
    hypothesis_id: str = Field(description="id of the chosen hypothesis, or 'none' if evidence supports no fault")
    root_cause: str
    confidence: float = Field(ge=0, le=1)
    recommended_mitigation: str
    recommended_permanent_fix: str
    rationale: str


Recorder = Callable[[ModelCallRecord], None]


class LLMReasoner:
    def __init__(self, client: ChatClient, record: Recorder, max_steps: int = 10):
        self.client, self.record, self.max_steps = client, record, max_steps

    # ------------------------------------------------------------------ plumbing
    def _log(self, agent: str, purpose: str, meta: ChatResult | None, t0: float, status: str = "ok", error: str | None = None):
        i, o = (meta.input_tokens, meta.output_tokens) if meta else (0, 0)
        self.record(ModelCallRecord(id=f"mc-{agent[:4]}-{int(time.time() * 1e6) % 10**9}", agent=agent, model=self.client.model_name,
                                    purpose=purpose, started_at=datetime.now(timezone.utc),
                                    duration_ms=int((time.perf_counter() - t0) * 1000), input_tokens=i, output_tokens=o,
                                    cost_usd=cost_usd(i, o), status=status, error=error))

    def _structured(self, agent: str, purpose: str, messages: list[dict], schema: type[BaseModel]):
        last = None
        for attempt in range(2):
            t0 = time.perf_counter()
            try:
                out, meta = self.client.structured(messages, schema)
                self._log(agent, purpose, meta, t0)
                return out
            except (ValidationError, ValueError) as e:
                last = str(e)[:400]
                self._log(agent, purpose, None, t0, status="invalid_output", error=last)
                messages = messages + [{"role": "user", "content": f"Your previous output was invalid: {last}. Return output matching the schema exactly."}]
            except Exception as e:  # provider/network error
                last = f"{type(e).__name__}: {e}"[:400]
                self._log(agent, purpose, None, t0, status="error", error=last)
                break
        raise RuntimeError(f"{agent}/{purpose}: {last}")

    @staticmethod
    def tool_schemas(names: set[str]) -> list[dict]:
        out = []
        for n in sorted(names):
            spec = REGISTRY[n]
            out.append({"type": "function", "function": {"name": n, "description": spec.description,
                                                         "parameters": spec.args_model.model_json_schema()}})
        return out

    @staticmethod
    def digest(evidence: list[Evidence], limit: int = 140) -> str:
        rows = sorted(evidence, key=lambda e: (e.type == ET.METRIC_NORMAL, e.timestamp))[:limit]
        return "\n".join(f"{e.id} | {e.timestamp:%H:%M}{'-' + format(e.end_timestamp, '%H:%M') if e.end_timestamp else ''} | {e.service} | "
                         f"{e.type.value} | {e.signal} | {e.content}" for e in rows)

    def _to_hypotheses(self, drafts: list[HypothesisDraft], ledger: dict[str, Evidence], agent: str) -> tuple[list[Hypothesis], list[str]]:
        hs, issues = [], []
        for d in drafts:
            sup = [e for e in d.supporting_evidence if e in ledger]
            bad = [e for e in d.supporting_evidence if e not in ledger]
            if bad:
                issues.append(f"dropped unknown evidence ids {bad} from {d.category.value}")
            if not sup:
                issues.append(f"discarded uncited hypothesis {d.category.value} on {d.component}")
                continue
            comp = d.component if d.component in TOPOLOGY.services else ledger[sup[0]].service
            ev = [ledger[e] for e in sup if ledger[e].type not in (ET.METRIC_NORMAL, ET.TOOL_ERROR)]
            trig = min((e.timestamp for e in ev), default=None)
            ends = [e.end_timestamp for e in ev if e.type == ET.METRIC_ANOMALY]
            end = max(ends) if ends and all(ends) else None
            hs.append(Hypothesis(id=f"h-{d.category.value}-{comp}", category=d.category, component=comp, statement=d.statement,
                                 trigger_time=trig, trigger_end=end, supporting_evidence=sup,
                                 contradicting_evidence=[e for e in d.contradicting_evidence if e in ledger],
                                 proposed_by=[agent], confidence=d.confidence))
        return merge_hypotheses(hs), issues

    # ------------------------------------------------------------------ planner
    def plan(self, incident: Incident, window_minutes: int = 110) -> InvestigationPlan:
        base = plan_heuristic(incident, window_minutes)
        topo = json.dumps({k: {"kind": v["kind"], "depends_on": v["depends_on"]} for k, v in TOPOLOGY.services.items()})
        draft: PlanDraft = self._structured("incident_commander", "plan", [
            {"role": "system", "content": "You are the Incident Commander. Turn an incident report into a focused, parallel investigation plan."},
            {"role": "user", "content": f"Incident: {incident.title}\n{incident.description}\nReported at {incident.reported_at:%H:%M} UTC.\n"
                                        f"Service topology: {topo}\nChoose the user-facing entry service, the components on its dependency path to "
                                        f"investigate, and one question each for code_investigator, telemetry_investigator, infrastructure_investigator."}],
            PlanDraft)
        entry = draft.entry_service if draft.entry_service in TOPOLOGY.services else base.entry_service
        focus = [s for s in draft.focus_services if s in TOPOLOGY.services] or base.focus_services
        if entry not in focus:
            focus.insert(0, entry)
        tasks = [SpecialistTask(agent=a, question=draft.questions.get(a) or QUESTIONS[a], focus_services=focus) for a in QUESTIONS]
        return InvestigationPlan(summary=draft.summary, entry_service=entry, focus_services=focus[:14], window_start=base.window_start,
                                 window_end=base.window_end, symptom_keywords=draft.symptom_keywords, tasks=tasks)

    # ------------------------------------------------------------------ specialists
    def investigate(self, agent: str, ctx: ToolContext, plan: InvestigationPlan, question: str, prior: list[Evidence]) -> SpecialistReport:
        t_start = time.perf_counter()
        tools = self.tool_schemas(ctx.allowed)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": ROLE_PROMPTS[agent] + "\n" + EVIDENCE_RULES},
            {"role": "user", "content": f"Question: {question}\nEntry service: {plan.entry_service}\nFocus components: {', '.join(plan.focus_services)}\n"
                                        f"Window: {plan.window_start:%H:%M}–{plan.window_end:%H:%M} UTC (default window is applied if you omit start/end).\n"
                                        f"Tool budget: {ctx.budget} calls. Investigate now."}]
        for _ in range(self.max_steps):
            if ctx.remaining <= 0:
                break
            t0 = time.perf_counter()
            try:
                res = self.client.chat(messages, tools)
                self._log(agent, "investigate", res, t0)
            except Exception as e:
                self._log(agent, "investigate", None, t0, status="error", error=str(e)[:300])
                raise
            if not res.tool_calls:
                break
            messages.append({"role": "assistant", "content": res.content, "tool_calls": [tc.__dict__ for tc in res.tool_calls]})
            for tc in res.tool_calls:
                out = ctx.call(tc.name, tc.args)
                if out is None:
                    rec = ctx.records[-1]
                    body = {"status": rec.status, "error": rec.error}
                else:
                    new_ids = set(out.data.get("evidence_ids", []))
                    body = {"summary": out.summary, "partial": out.partial,
                            "evidence": [{"id": e.id, "time": e.timestamp.strftime("%H:%M"), "type": e.type.value, "signal": e.signal,
                                          "service": e.service, "content": e.content} for e in ctx.evidence if e.id in new_ids],
                            "data": _shrink(out.data)}
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(body, default=str)[:6000]})
        ledger = {e.id: e for e in [*prior, *ctx.evidence]}
        out: SpecialistOutput = self._structured(agent, "report", messages + [{"role": "user", "content":
            "Write your report now. Cite only evidence ids returned by your tools. Root-cause categories must come from the schema enum."}],
            SpecialistOutput)
        findings, issues = [], []
        for f in out.findings:
            ids = [i for i in f.evidence_ids if i in ledger]
            if f.kind == FindingKind.OBSERVATION and not ids:
                issues.append(f"dropped uncited observation: {f.statement[:80]}")
                continue
            findings.append(f.model_copy(update={"evidence_ids": ids}))
        hyps, h_issues = self._to_hypotheses(out.hypotheses, ledger, agent)
        errs = [r.error for r in ctx.records if r.error] + issues + h_issues
        return SpecialistReport(agent=agent, question=question, summary=out.summary, findings=findings, hypotheses=hyps,
                                tool_calls=ctx.used, evidence_ids=[e.id for e in ctx.evidence], errors=errs,
                                duration_ms=int((time.perf_counter() - t_start) * 1000), status="partial" if errs else "completed")

    # ------------------------------------------------------------------ synthesis
    def synthesize(self, evidence: list[Evidence], local: list[Hypothesis], symptom: dict | None) -> tuple[list[Hypothesis], list[str]]:
        ledger = {e.id: e for e in evidence}
        locals_txt = "\n".join(f"{h.id}: {h.statement} (by {','.join(h.proposed_by)}, conf {h.confidence}, evidence {h.supporting_evidence})" for h in local)
        out: HypothesisSet = self._structured("incident_commander", "hypotheses", [
            {"role": "system", "content": "You are the Incident Commander synthesising specialist findings into competing root-cause hypotheses. "
                                          "Include plausible alternatives (including symptoms that might be mistaken for causes) so they can be tested.\n" + EVIDENCE_RULES},
            {"role": "user", "content": f"User-facing symptom: {symptom['description'] if symptom else 'none detected'}\n\nEvidence ledger:\n{self.digest(evidence)}\n\n"
                                        f"Specialist hypotheses:\n{locals_txt or '(none)'}\n\nReturn the full candidate list (3-8 hypotheses)."}],
            HypothesisSet)
        hs, issues = self._to_hypotheses(out.hypotheses, ledger, "incident_commander")
        return merge_hypotheses([*local, *hs]), issues

    # ------------------------------------------------------------------ critic
    def critique(self, hs: list[Hypothesis], det_hs: list[Hypothesis], det_report: CriticReport, evidence: list[Evidence],
                 symptom: dict | None, round_no: int, max_rounds: int) -> tuple[list[Hypothesis], CriticReport]:
        det = {h.id: h for h in det_hs}
        checks = {v.hypothesis_id: v for v in det_report.verdicts}
        desc = "\n".join(f"{h.id} [{h.category.value} on {h.component}] trigger={h.trigger_time:%H:%M}" if h.trigger_time else f"{h.id} trigger=?"
                         for h in hs)
        det_txt = "\n".join(f"{hid}: checks={v.checks} notes={v.reasons}" for hid, v in checks.items())
        out: CriticOutput = self._structured("critic", "critique", [
            {"role": "system", "content": "You are the Critic. Your job is to DISPROVE hypotheses, not to agree. For each: does the timeline support it? "
                                          "Is there contradicting evidence? Is it merely a symptom of an earlier cause (set verdict=symptom and explained_by)? "
                                          "What evidence would distinguish the top candidates? You may request specific tool calls."},
            {"role": "user", "content": f"Symptom onset: {symptom['onset'] if symptom else 'none'}\nHypotheses:\n{desc}\n\n"
                                        f"Deterministic checks (authoritative facts about timestamps):\n{det_txt}\n\nEvidence:\n{self.digest(evidence)}"}],
            CriticOutput)
        by_id = {v.hypothesis_id: v for v in out.verdicts}
        new, verdicts = [], []
        for h in hs:
            h = h.model_copy(deep=True)
            v = by_id.get(h.id)
            d = det.get(h.id)
            hard = d is not None and d.status == HS.REJECTED and any(checks[h.id].checks.get(k) == "fail" for k in ("timeline", "persistence", "expected_signals"))
            if hard:
                h.status, h.critic_notes = HS.REJECTED, list(d.critic_notes)
                h.confidence = min(h.confidence, 0.1)
            elif v:
                h.status = HS(v.verdict)
                h.critic_notes = v.reasons
                h.confidence = v.confidence
                if v.verdict == "symptom":
                    up = next((x for x in hs if x.id == v.explained_by), None)
                    if up and (up.trigger_time is None or h.trigger_time is None or up.trigger_time <= h.trigger_time + TOL):
                        h.explained_by = up.id
                    else:
                        h.status = HS.INCONCLUSIVE
                        h.critic_notes.append("claimed upstream cause does not precede this hypothesis; downgraded to inconclusive")
            else:
                h.status = d.status if d else HS.INCONCLUSIVE
                h.critic_notes = (d.critic_notes if d else []) + ["critic returned no verdict; deterministic checks applied"]
            new.append(h)
            verdicts.append(CriticVerdict(hypothesis_id=h.id, verdict=h.status, reasons=h.critic_notes or ["no notes"],
                                          checks=checks[h.id].checks if h.id in checks else {}, confidence_after=h.confidence))
        reqs = []
        if round_no < max_rounds:
            for r in out.evidence_requests[:6]:
                owner = TOOL_OWNER.get(r.tool)
                if owner:
                    reqs.append(r.model_copy(update={"agent": owner}))
        return new, CriticReport(round=round_no, verdicts=verdicts, distinguishing_questions=out.distinguishing_questions,
                                 evidence_requests=reqs, summary=out.summary)

    # ------------------------------------------------------------------ conclusion
    def choose_root_cause(self, hs: list[Hypothesis], evidence: list[Evidence], symptom: dict | None) -> RootCauseChoice:
        desc = "\n".join(f"{h.id} [{h.category.value} on {h.component}] status={h.status.value} conf={h.confidence} "
                         f"trigger={h.trigger_time:%H:%M} notes={h.critic_notes}" if h.trigger_time else f"{h.id} status={h.status.value}" for h in hs)
        return self._structured("incident_commander", "root_cause", [
            {"role": "system", "content": "You are the Incident Commander writing the final root-cause determination. Choose the hypothesis that is the "
                                          "underlying cause (not a symptom). If the evidence shows no real user-facing degradation, answer hypothesis_id='none'. "
                                          "Confidence must reflect verification: lower it when alternatives remain plausible."},
            {"role": "user", "content": f"Symptom: {symptom['description'] if symptom else 'none detected'}\nHypotheses:\n{desc}\n\nEvidence:\n{self.digest(evidence, 80)}"}],
            RootCauseChoice)


def _shrink(data: dict) -> dict:
    """Keep tool payloads small for the model: drop raw series, cap lists."""
    out = {}
    for k, v in data.items():
        if k in ("evidence_ids",):
            continue
        if isinstance(v, list):
            out[k] = v[:12]
        else:
            out[k] = v
    return out
