"""Heuristic (offline) reasoner: deterministic planning and investigation procedures.

These run when no LLM is configured, giving a fully reproducible baseline. They use exactly the
same tools, budgets and least-privilege toolsets as the LLM agents — only the decision-making differs.
"""
from __future__ import annotations

import re
from datetime import timedelta

from ..domain.models import (Evidence, EvidenceType as ET, Finding, FindingKind, Incident, InvestigationPlan,
                             SpecialistReport, SpecialistTask)
from ..scenarios.builder import TOPOLOGY
from ..tools.catalog import GOLDEN
from ..tools.runtime import ToolContext
from .reasoning import generate_hypotheses

KEYWORDS: list[tuple[str, str]] = [
    (r"order history", "checkout-service"), (r"order search|search", "search-service"),
    (r"product page|catalog|product", "catalog-service"), (r"inventory|stock", "inventory-service"),
    (r"email|confirmation|order-worker|queue|fulfil", "order-worker"), (r"payment", "payments-service"),
    (r"checkout", "checkout-service"), (r"whole site|entire site|site is|everything|all pages|homepage", "web-gateway"),
]

QUESTIONS = {
    "code_investigator": "Which deployments, commits or code/config changes landed in the window, and could any of them produce these symptoms?",
    "telemetry_investigator": "When exactly did user-facing latency/errors begin, which services and endpoints degraded first, and what do logs and traces show?",
    "infrastructure_investigator": "Are databases, caches, queues, containers, dependencies or runtime configuration unhealthy, and when did that start?",
}


def mentioned_services(text: str) -> list[str]:
    text_l = text.lower()
    hits = []
    for pattern, svc in KEYWORDS:
        m = re.search(pattern, text_l)
        if m:
            hits.append((m.start(), svc))
    for name in TOPOLOGY.services:
        i = text_l.find(name)
        if i >= 0:
            hits.append((i - 0.5, name))
    hits.sort()
    return list(dict.fromkeys(s for _, s in hits))


def dependency_closure(entry: str, depth: int = 2) -> list[str]:
    out, frontier = [entry], [entry]
    for _ in range(depth):
        nxt = []
        for s in frontier:
            for d in TOPOLOGY.services.get(s, {}).get("depends_on", []):
                if d not in out:
                    out.append(d)
                    nxt.append(d)
        frontier = nxt
    return out


def plan_heuristic(incident: Incident, window_minutes: int = 110) -> InvestigationPlan:
    svcs = mentioned_services(incident.title + " " + incident.description) or ["web-gateway"]
    entry = svcs[0]
    focus = dependency_closure(entry)
    for s in svcs[1:]:
        for d in dependency_closure(s, 1):
            if d not in focus:
                focus.append(d)
    if entry in TOPOLOGY.services["web-gateway"]["depends_on"] and "web-gateway" not in focus:
        focus.append("web-gateway")
    kw = [w for w in ("latency", "slow", "timeout", "500", "error", "crash", "restart", "missing", "delayed", "failing")
          if w in incident.description.lower()]
    start = incident.reported_at - timedelta(minutes=window_minutes)
    tasks = [SpecialistTask(agent=a, question=q, focus_services=focus) for a, q in QUESTIONS.items()]
    return InvestigationPlan(summary=f"Symptom reported on {entry}. Investigate {len(focus)} components on its dependency path "
                                     f"between {start:%H:%M} and {incident.reported_at:%H:%M} UTC; specialists run in parallel.",
                             entry_service=entry, focus_services=focus[:14], window_start=start, window_end=incident.reported_at,
                             symptom_keywords=kw, tasks=tasks)


def _kind(s: str) -> str:
    return TOPOLOGY.services.get(s, {}).get("kind", "service")


def _metrics_for(s: str) -> list[str]:
    return ["worker.throughput_per_min"] if _kind(s) == "worker" else GOLDEN


def _findings(evidence: list[Evidence], limit: int = 8) -> list[Finding]:
    """Turn evidence into observation findings, plus a timeline inference."""
    obs = [e for e in evidence if e.type not in (ET.METRIC_NORMAL,) and not e.metadata.get("background")]
    obs.sort(key=lambda e: e.timestamp)
    out = [Finding(kind=FindingKind.OBSERVATION, statement=e.content, evidence_ids=[e.id], confidence=0.95) for e in obs[:limit]]
    anomalies = [e for e in obs if e.type == ET.METRIC_ANOMALY]
    if len(anomalies) >= 2:
        first = anomalies[0]
        out.append(Finding(kind=FindingKind.INFERENCE, confidence=0.6, evidence_ids=[a.id for a in anomalies[:4]],
                           statement=f"Earliest sustained anomaly in this domain is {first.service} {first.signal} at {first.timestamp:%H:%M}; "
                                     f"later anomalies ({', '.join(f'{a.service} {a.timestamp:%H:%M}' for a in anomalies[1:4])}) may be downstream effects."))
    return out


def _report(agent: str, question: str, ctx: ToolContext, entry: str) -> SpecialistReport:
    hyps = generate_hypotheses(ctx.evidence, entry)
    for h in hyps:
        h.proposed_by = [agent]
    errs = [r.error for r in ctx.records if r.error]
    anomalies = sum(1 for e in ctx.evidence if e.type == ET.METRIC_ANOMALY)
    top = sorted(hyps, key=lambda h: -h.confidence)[:2]
    summary = (f"{ctx.used} tool calls, {len(ctx.evidence)} evidence items ({anomalies} anomalies). "
               + (f"Leading local hypotheses: {', '.join(f'{h.category.value} on {h.component}' for h in top)}." if top else "No local hypothesis."))
    return SpecialistReport(agent=agent, question=question, summary=summary, findings=_findings(ctx.evidence), hypotheses=hyps,
                            tool_calls=ctx.used, evidence_ids=[e.id for e in ctx.evidence], errors=errs,
                            status="partial" if errs else "completed")


def run_telemetry(ctx: ToolContext, plan: InvestigationPlan) -> SpecialistReport:
    entry = plan.entry_service
    ctx.call("get_service_topology")
    ctx.call("query_metrics", {"service": entry, "metrics": _metrics_for(entry)})
    ctx.call("search_logs", {"level": "WARN"})
    if _kind(entry) == "service":
        ctx.call("get_traces", {"service": entry})
    others = [s for s in plan.focus_services if s != entry and _kind(s) in ("service", "worker")]
    if "web-gateway" in ctx.providers.telemetry.topology().services and "web-gateway" not in others and entry != "web-gateway":
        others.append("web-gateway")
    for s in others:
        if ctx.remaining <= 0:
            break
        ctx.call("query_metrics", {"service": s, "metrics": _metrics_for(s)})
    return _report("telemetry_investigator", QUESTIONS["telemetry_investigator"], ctx, entry)


def run_infrastructure(ctx: ToolContext, plan: InvestigationPlan) -> SpecialistReport:
    entry, focus = plan.entry_service, plan.focus_services
    ctx.call("get_infra_events")
    for s in focus:
        k = _kind(s)
        if k == "database":
            ctx.call("query_database_health", {"database": s})
            if s == "orders-db":
                ctx.call("get_slow_queries", {"database": s})
        elif k == "cache":
            ctx.call("query_redis_health", {"cache": s})
        elif k in ("third_party", "infrastructure"):
            ctx.call("get_dependency_status", {"name": s})
        elif k == "queue":
            ctx.call("get_queue_status", {"queue": s})
    if _kind(entry) in ("service", "worker"):
        ctx.call("inspect_container_metrics", {"service": entry})
        if _kind(entry) == "service":
            ctx.call("inspect_environment", {"service": entry})
    for s in [s for s in focus if s != entry and _kind(s) in ("service", "worker")]:
        if ctx.remaining <= 0:
            break
        if _kind(s) == "service":
            ctx.call("inspect_environment", {"service": s})
        ctx.call("inspect_container_metrics", {"service": s})
    return _report("infrastructure_investigator", QUESTIONS["infrastructure_investigator"], ctx, entry)


def run_code(ctx: ToolContext, plan: InvestigationPlan) -> SpecialistReport:
    out = ctx.call("get_recent_deployments", {})
    deploys = out.data["deployments"] if out else []
    deploys.sort(key=lambda d: d["completed_at"], reverse=True)
    for d in deploys:
        for sha in d["commit_shas"]:
            if ctx.remaining <= 1:
                break
            ctx.call("inspect_commit", {"sha": sha})
    if ctx.remaining > 0:
        ctx.call("list_commits", {"service": plan.entry_service})
    return _report("code_investigator", QUESTIONS["code_investigator"], ctx, plan.entry_service)


def run_generalist(ctx: ToolContext, plan: InvestigationPlan) -> SpecialistReport:
    """Single-agent baseline: one agent, all tools, one budget, sequential."""
    entry, focus = plan.entry_service, plan.focus_services
    ctx.call("query_metrics", {"service": entry, "metrics": _metrics_for(entry)})
    ctx.call("search_logs", {"level": "WARN"})
    if _kind(entry) == "service":
        ctx.call("get_traces", {"service": entry})
    dep = ctx.call("get_recent_deployments", {})
    for d in (dep.data["deployments"] if dep else [])[-2:]:
        for sha in d["commit_shas"][:1]:
            ctx.call("inspect_commit", {"sha": sha})
    ctx.call("get_infra_events")
    for s in focus:
        if ctx.remaining <= 0:
            break
        k = _kind(s)
        if k == "database":
            ctx.call("query_database_health", {"database": s})
        elif k == "cache":
            ctx.call("query_redis_health", {"cache": s})
        elif k in ("third_party", "infrastructure"):
            ctx.call("get_dependency_status", {"name": s})
        elif k == "queue":
            ctx.call("get_queue_status", {"queue": s})
    if _kind(entry) in ("service", "worker") and ctx.remaining > 0:
        ctx.call("inspect_container_metrics", {"service": entry})
    for s in [s for s in focus if s != entry and _kind(s) in ("service", "worker")] + (["web-gateway"] if "web-gateway" in ctx.providers.telemetry.topology().services else []):
        if ctx.remaining <= 0:
            break
        ctx.call("query_metrics", {"service": s, "metrics": _metrics_for(s)})
    return _report("generalist", "Investigate the incident end-to-end and identify the most likely root cause.", ctx, entry)


def run_followups(ctxs: dict[str, ToolContext], requests: list[dict]) -> list[str]:
    done = []
    for r in requests:
        ctx = ctxs.get(r["agent"])
        if ctx and ctx.call(r["tool"], r["args"]) is not None:
            done.append(f"{r['agent']}.{r['tool']}({r['args']})")
    return done



def plan_capture(incident, capture):
    """Use the captured window and registered sandbox topology, not synthetic defaults."""
    focus = ["checkout-service", "orders-db"]
    return InvestigationPlan(summary="Investigate recorded checkout and database telemetry; unavailable sources are reported as missing.",
                             entry_service=focus[0], focus_services=focus, window_start=capture.window_start,
                             window_end=capture.reported_at,
                             tasks=[SpecialistTask(agent=a, question=q, focus_services=focus) for a, q in QUESTIONS.items()])
