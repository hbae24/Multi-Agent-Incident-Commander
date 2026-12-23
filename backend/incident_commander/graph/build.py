"""The investigation graph.

    intake → planner → ┬ code_investigator ─────────┐
                       ├ telemetry_investigator ────┼→ aggregate → hypotheses → critic ─┬→ root_cause → remediation → approval → execute → report
                       └ infrastructure_investigator┘                ↑               │
                                                                     └── followup ←──┘  (bounded: max_critic_rounds)

Architectures for the experiment share every node; they differ only in topology:
  * single_agent:        intake → generalist → aggregate → hypotheses → root_cause → …
  * multi_agent:         parallel specialists, no critic (naive correlation ranking)
  * multi_agent_critic:  the full graph above
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from ..agents import heuristic
from ..agents.llm_agents import LLMReasoner
from ..agents.playbook import PLAYBOOK, pr_diff_for, propose_remediation
from ..agents.reasoning import build_root_cause, critic_review, detect_symptom, generate_hypotheses, merge_hypotheses
from ..agents.report import render_report
from ..domain.models import (ActionResult, ApprovalDecision, Architecture, CriticReport, Evidence, HumanApproval, Hypothesis,
                             Incident, InvestigationPlan, ModelCallRecord, NodeRun, Remediation, RootCause, SpecialistReport)
from ..tools.catalog import REGISTRY, TOOLSETS
from ..tools.runtime import ToolContext
from .state import InvestigationContext, InvestigationState

SPECIALISTS = ["code_investigator", "telemetry_investigator", "infrastructure_investigator"]
HEURISTIC_RUN = {"code_investigator": heuristic.run_code, "telemetry_investigator": heuristic.run_telemetry,
                 "infrastructure_investigator": heuristic.run_infrastructure, "generalist": heuristic.run_generalist}


def _dump(m) -> dict:
    return m.model_dump(mode="json")


def _evidence(state) -> list[Evidence]:
    return [Evidence.model_validate(e) for e in state.get("evidence", [])]


def _hyps(state) -> list[Hypothesis]:
    return [Hypothesis.model_validate(h) for h in state.get("hypotheses", []) or []]


def traced(name: str):
    """Wrap a node: emit live status events and append a NodeRun to the trace."""
    def deco(fn: Callable[..., dict]):
        def wrapper(state: InvestigationState, runtime: Runtime[InvestigationContext]) -> dict:
            ctx = runtime.context
            started = datetime.now(timezone.utc)
            t0 = time.perf_counter()
            ctx.emit("node_started", {"node": name, "started_at": started.isoformat()})
            if ctx.settings.node_delay_s and name not in SPECIALISTS and name != "generalist":
                time.sleep(ctx.settings.node_delay_s)
            try:
                update = fn(state, ctx) or {}
            except GraphInterrupt:
                ctx.emit("node_interrupted", {"node": name})
                raise
            except Exception as e:
                run = NodeRun(node=name, status="failed", started_at=started, ended_at=datetime.now(timezone.utc),
                              duration_ms=int((time.perf_counter() - t0) * 1000), error=f"{type(e).__name__}: {e}")
                ctx.emit("node_failed", _dump(run))
                raise
            summary = update.pop("_summary", "")
            run = NodeRun(node=name, status="completed", started_at=started, ended_at=datetime.now(timezone.utc),
                          duration_ms=int((time.perf_counter() - t0) * 1000), summary=summary)
            ctx.emit("node_completed", _dump(run))
            update.setdefault("node_runs", []).append(_dump(run))
            return update
        # NB: no functools.wraps — LangGraph inspects the signature to inject `runtime`
        wrapper.__name__ = name
        return wrapper
    return deco


def _reasoner(ctx: InvestigationContext, sink: list[dict]) -> LLMReasoner | None:
    if ctx.client is None:
        return None

    def record(rec: ModelCallRecord) -> None:
        sink.append(_dump(rec))
        ctx.emit("model_call", _dump(rec))
    return LLMReasoner(ctx.client, record)


def _tool_ctx(ctx: InvestigationContext, agent: str, plan: InvestigationPlan, budget: int, toolset: str | None = None) -> ToolContext:
    return ToolContext(agent=agent, allowed=TOOLSETS[toolset or agent], budget=budget, registry=REGISTRY, providers=ctx.providers,
                       window_start=plan.window_start, window_end=plan.window_end, faults=ctx.faults, ids=ctx.ids,
                       on_event=lambda kind, p: ctx.emit(kind, p), delay_s=ctx.settings.delay_s)


# ---------------------------------------------------------------------------------------------- nodes

@traced("intake")
def intake(state, ctx: InvestigationContext):
    inc = Incident.model_validate(state["incident"])
    ctx.ids.seed([e["id"] for e in state.get("evidence", [])] + [t["id"] for t in state.get("tool_calls", [])])
    return {"status": "investigating", "critic_round": 0, "_summary": f"Incident accepted: {inc.title} ({inc.severity})"}


@traced("planner")
def planner(state, ctx: InvestigationContext):
    inc = Incident.model_validate(state["incident"])
    calls: list[dict] = []
    r = _reasoner(ctx, calls)
    errors = []
    plan = None
    from ..providers.capture import TelemetryCapture
    if isinstance(ctx.scenario, TelemetryCapture):
        plan = heuristic.plan_capture(inc, ctx.scenario)
    elif r:
        try:
            plan = r.plan(inc)
        except Exception as e:
            errors.append(f"planner LLM failed, using heuristic plan: {e}")
    plan = plan or heuristic.plan_heuristic(inc)
    return {"plan": _dump(plan), "model_calls": calls, "errors": errors,
            "_summary": f"Entry {plan.entry_service}; {len(plan.focus_services)} focus components; window {plan.window_start:%H:%M}–{plan.window_end:%H:%M}"}


def _specialist(agent: str):
    @traced(agent)
    def node(state, ctx: InvestigationContext):
        plan = InvestigationPlan.model_validate(state["plan"]) if state.get("plan") else None
        calls: list[dict] = []
        errors: list[str] = []
        if plan is None:  # single-agent architecture plans for itself
            inc = Incident.model_validate(state["incident"])
            r = _reasoner(ctx, calls)
            try:
                from ..providers.capture import TelemetryCapture
                plan = (heuristic.plan_capture(inc, ctx.scenario) if isinstance(ctx.scenario, TelemetryCapture)
                        else r.plan(inc) if r else None)
            except Exception as e:
                errors.append(f"generalist planning LLM failed: {e}")
            plan = plan or heuristic.plan_heuristic(inc)
        tctx = _tool_ctx(ctx, agent, plan, ctx.settings.budgets[agent])
        task = next((t for t in plan.tasks if t.agent == agent), None)
        question = task.question if task else "Investigate the incident end-to-end and identify the most likely root cause."
        t0 = time.perf_counter()
        report = None
        r = _reasoner(ctx, calls)
        if r:
            try:
                report = r.investigate(agent, tctx, plan, question, prior=_evidence(state))
            except Exception as e:
                errors.append(f"{agent} LLM failed ({e}); continuing with heuristic procedure on remaining budget")
        if report is None:
            try:
                report = HEURISTIC_RUN[agent](tctx, plan)
            except Exception as e:  # a failed specialist degrades the investigation, it does not abort it
                errors.append(f"{agent} failed: {type(e).__name__}: {e}")
                report = SpecialistReport(agent=agent, question=question, summary="Specialist failed; see errors.", status="failed",
                                          errors=[str(e)], tool_calls=tctx.used, evidence_ids=[e.id for e in tctx.evidence])
        report.duration_ms = int((time.perf_counter() - t0) * 1000)
        out = {"evidence": [_dump(e) for e in tctx.evidence], "reports": {agent: _dump(report)},
               "tool_calls": [_dump(t) for t in tctx.records], "model_calls": calls, "errors": errors, "_summary": report.summary}
        if not state.get("plan"):
            out["plan"] = _dump(plan)
        return out
    node.__name__ = agent
    return node


@traced("aggregate")
def aggregate(state, ctx: InvestigationContext):
    plan = InvestigationPlan.model_validate(state["plan"])
    from ..agents.reasoning import EvidenceIndex
    symptom = detect_symptom(EvidenceIndex(_evidence(state)), plan.entry_service)
    n = len(state.get("evidence", []))
    return {"symptom": symptom,
            "_summary": f"{n} evidence items merged; " + (f"symptom onset {symptom['onset'][11:16]} on {symptom['service']} ({symptom['signal']})"
                                                          if symptom else "no user-facing symptom detected")}


@traced("hypotheses")
def hypotheses(state, ctx: InvestigationContext):
    ev = _evidence(state)
    plan = InvestigationPlan.model_validate(state["plan"])
    local = [Hypothesis.model_validate(h) for rep in state.get("reports", {}).values() for h in rep.get("hypotheses", [])]
    calls: list[dict] = []
    errors: list[str] = []
    r = _reasoner(ctx, calls)
    hs = None
    if r and state.get("architecture") != Architecture.SINGLE_AGENT.value:
        try:
            hs, issues = r.synthesize(ev, local, state.get("symptom"))
            errors += issues
        except Exception as e:
            errors.append(f"hypothesis synthesis LLM failed, using rule-based synthesis: {e}")
    if hs is None:
        hs = local if r else merge_hypotheses([*local, *generate_hypotheses(ev, plan.entry_service)])
    # keep proposer attribution from specialists
    hs = sorted(hs, key=lambda h: -h.confidence)
    return {"hypotheses": [_dump(h) for h in hs], "model_calls": calls, "errors": errors,
            "_summary": f"{len(hs)} candidate hypotheses: " + ", ".join(f"{h.category.value}@{h.component}" for h in hs[:4])}


@traced("critic")
def critic(state, ctx: InvestigationContext):
    round_no = int(state.get("critic_round") or 0) + 1
    ev = _evidence(state)
    hs = _hyps(state)
    det_hs, det_report = critic_review(hs, ev, state.get("symptom"), round_no, ctx.settings.max_critic_rounds)
    calls: list[dict] = []
    errors: list[str] = []
    new_hs, report = det_hs, det_report
    r = _reasoner(ctx, calls)
    if r:
        try:
            new_hs, report = r.critique(hs, det_hs, det_report, ev, state.get("symptom"), round_no, ctx.settings.max_critic_rounds)
        except Exception as e:
            errors.append(f"critic LLM failed, deterministic critic applied: {e}")
    return {"hypotheses": [_dump(h) for h in new_hs], "critic_reports": [_dump(report)], "critic_round": round_no,
            "pending_requests": [_dump(q) for q in report.evidence_requests], "model_calls": calls, "errors": errors,
            "_summary": report.summary}


def route_after_critic(state) -> str:
    return "followup" if state.get("pending_requests") else "root_cause"


@traced("followup")
def followup(state, ctx: InvestigationContext):
    plan = InvestigationPlan.model_validate(state["plan"])
    reqs = state.get("pending_requests", [])
    agents = {r["agent"] for r in reqs}
    # calls are attributed to the critic's follow-up, but run with the *owning specialist's* least-privilege toolset
    tctxs = {a: _tool_ctx(ctx, "critic_followup", plan, ctx.settings.budgets["followup"], toolset=a) for a in agents}
    done = heuristic.run_followups(tctxs, reqs)
    ev = [e for t in tctxs.values() for e in t.evidence]
    recs = [r for t in tctxs.values() for r in t.records]
    return {"evidence": [_dump(e) for e in ev], "tool_calls": [_dump(t) for t in recs], "pending_requests": [],
            "_summary": f"{len(done)}/{len(reqs)} critic evidence requests fulfilled; {len(ev)} new evidence items"}


@traced("root_cause")
def root_cause(state, ctx: InvestigationContext):
    ev = _evidence(state)
    hs = _hyps(state)
    use_critic = state.get("architecture") == Architecture.MULTI_AGENT_CRITIC.value
    calls: list[dict] = []
    errors: list[str] = []
    r = _reasoner(ctx, calls)
    choice = None
    if r:
        try:
            choice = r.choose_root_cause(hs, ev, state.get("symptom"))
        except Exception as e:
            errors.append(f"root-cause LLM failed, deterministic selection used: {e}")
    rc = build_root_cause(hs, ev, state.get("symptom"), use_critic, PLAYBOOK, preferred=choice.hypothesis_id if choice else None)
    if choice and rc.category.value != "no_fault_found" and choice.hypothesis_id != "none":
        rc = rc.model_copy(update={"root_cause": choice.root_cause, "confidence": choice.confidence,
                                   "recommended_mitigation": choice.recommended_mitigation,
                                   "recommended_permanent_fix": choice.recommended_permanent_fix})
    return {"root_cause": _dump(rc), "model_calls": calls, "errors": errors,
            "_summary": f"{rc.category.value} on {rc.affected_service} ({rc.confidence:.0%})"}


@traced("remediation")
def remediation(state, ctx: InvestigationContext):
    rc = RootCause.model_validate(state["root_cause"])
    rem = propose_remediation(rc, _evidence(state))
    n = sum(1 for a in rem.immediate + rem.permanent if a.requires_approval)
    return {"remediation": _dump(rem), "_summary": f"{len(rem.immediate)} immediate + {len(rem.permanent)} permanent actions; {n} need approval"}


@traced("approval")
def approval(state, ctx: InvestigationContext):
    rem = Remediation.model_validate(state["remediation"])
    gated = [a for a in rem.immediate + rem.permanent if a.requires_approval]
    if not gated:
        appr = HumanApproval(status="not_required", decided_at=datetime.now(timezone.utc))
        return {"approval": _dump(appr), "_summary": "no actions require approval"}
    # Pause here. The checkpoint is persisted; the API resumes with Command(resume=decision).
    answer = interrupt({"type": "approval_request", "actions": [_dump(a) for a in gated]})
    answer = answer if isinstance(answer, dict) else {}
    valid = {a.id for a in gated}
    decisions = [ApprovalDecision.model_validate(d) for d in answer.get("decisions", []) if d.get("action_id") in valid]
    approved = {d.action_id for d in decisions if d.decision == "approve"}
    status = "approved" if approved == valid else "partially_approved" if approved else "rejected"
    appr = HumanApproval(status=status, approver=answer.get("approver") or "unknown", comment=answer.get("comment"),
                         decisions=decisions, decided_at=datetime.now(timezone.utc))
    return {"approval": _dump(appr), "status": "executing", "_summary": f"{status}: {len(approved)}/{len(valid)} actions approved"}


@traced("execute")
def execute(state, ctx: InvestigationContext):
    rem = Remediation.model_validate(state["remediation"])
    rc = RootCause.model_validate(state["root_cause"])
    appr = HumanApproval.model_validate(state["approval"]) if state.get("approval") else None
    approved = {d.action_id for d in (appr.decisions if appr else []) if d.decision == "approve"}
    ev = _evidence(state)
    results = []
    for a in rem.immediate + rem.permanent:
        if a.requires_approval and a.id not in approved:
            results.append(ActionResult(action_id=a.id, status="skipped", output=f"not approved: {a.title}"))
            continue
        artifact = None
        if a.kind == "open_pull_request":
            artifact = pr_diff_for(rc, ev)
            out = f"Opened PR (simulated) on {a.target}: {a.title}"
        elif a.kind == "create_issue":
            artifact = f"## {a.title}\n\nRoot cause: {rc.root_cause}\n\nTimeline:\n" + "\n".join(
                f"- {l.timestamp:%H:%M} {l.component}: {l.description}" for l in rc.causal_chain if l.timestamp)
            out = f"Created issue (simulated): {a.title}"
        else:
            out = f"Executed (simulated) {a.kind} on {a.target} with {a.params or 'defaults'}. No real infrastructure was changed."
        results.append(ActionResult(action_id=a.id, status="executed", output=out, artifact=artifact))
    n = sum(1 for r in results if r.status == "executed")
    return {"action_results": [_dump(r) for r in results], "_summary": f"{n} action(s) executed (simulated), {len(results) - n} skipped"}


@traced("report")
def report(state, ctx: InvestigationContext):
    rc = RootCause.model_validate(state["root_cause"])
    rem = Remediation.model_validate(state["remediation"]) if state.get("remediation") else None
    appr = HumanApproval.model_validate(state["approval"]) if state.get("approval") else None
    results = [ActionResult.model_validate(r) for r in state.get("action_results", []) or []]
    md = render_report(Incident.model_validate(state["incident"]), rc, _hyps(state), _evidence(state), rem, appr, results,
                       state.get("architecture", ""), {"tool_calls": len(state.get("tool_calls", [])), "evidence": len(state.get("evidence", [])),
                                                       "model_calls": len(state.get("model_calls", []))})
    return {"report_markdown": md, "status": "completed", "_summary": "report written"}


# ---------------------------------------------------------------------------------------------- builder

def build_graph(architecture: Architecture | str, include_approval: bool = True, checkpointer: Any = None):
    arch = Architecture(architecture)
    g = StateGraph(InvestigationState, context_schema=InvestigationContext)
    g.add_node("intake", intake)
    g.add_node("aggregate", aggregate)
    g.add_edge(START, "intake")
    if arch == Architecture.SINGLE_AGENT:
        g.add_node("generalist", _specialist("generalist"))
        g.add_edge("intake", "generalist")
        g.add_edge("generalist", "aggregate")
    else:
        g.add_node("planner", planner)
        g.add_edge("intake", "planner")
        for s in SPECIALISTS:
            g.add_node(s, _specialist(s))
            g.add_edge("planner", s)
        g.add_edge(SPECIALISTS, "aggregate")  # join: waits for all three
    g.add_node("hypotheses", hypotheses)
    g.add_edge("aggregate", "hypotheses")
    if arch == Architecture.MULTI_AGENT_CRITIC:
        g.add_node("critic", critic)
        g.add_node("followup", followup)
        g.add_edge("hypotheses", "critic")
        g.add_conditional_edges("critic", route_after_critic, {"followup": "followup", "root_cause": "root_cause"})
        g.add_edge("followup", "hypotheses")
    else:
        g.add_edge("hypotheses", "root_cause")
    g.add_node("root_cause", root_cause)
    g.add_node("remediation", remediation)
    g.add_node("report", report)
    g.add_edge("root_cause", "remediation")
    if include_approval:
        g.add_node("approval", approval)
        g.add_node("execute", execute)
        g.add_edge("remediation", "approval")
        g.add_edge("approval", "execute")
        g.add_edge("execute", "report")
    else:
        g.add_edge("remediation", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)


def graph_shape(architecture: Architecture | str, include_approval: bool = True) -> dict:
    """Nodes/edges for the UI, taken from the compiled LangGraph (not hand-maintained)."""
    dg = build_graph(architecture, include_approval).get_graph()
    nodes = [n for n in dg.nodes if n not in ("__start__", "__end__")]
    edges = [{"source": e.source, "target": e.target, "conditional": e.conditional} for e in dg.edges
             if e.source not in ("__start__",) and e.target not in ("__end__",)]
    return {"architecture": Architecture(architecture).value, "nodes": nodes, "edges": edges}

