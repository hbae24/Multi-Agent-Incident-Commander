"""Tool definitions. Each tool queries a provider, runs deterministic analysis and returns
compact data plus Evidence drafts. Tools are the *only* place Evidence is created."""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from ..analysis.signals import cluster_logs, code_risks, detect_anomaly, downsample
from ..domain.models import EvidenceType as ET
from ..scenarios.builder import TOPOLOGY
from .runtime import EvidenceDraft, ToolContext, ToolError, ToolOutput, ToolSpec

GOLDEN = ["http.latency_p95_ms", "http.error_rate", "http.rps"]


def _win(ctx: ToolContext, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    return (start or ctx.window_start, end or ctx.window_end)


def _metric_evidence(ctx: ToolContext, service: str, name: str, start: datetime, end: datetime, source: str) -> tuple[dict, EvidenceDraft | None]:
    s = ctx.providers.telemetry.query_metric(service, name, start, end)
    if s is None or not s.points:
        return {"metric": name, "available": False}, None
    a = detect_anomaly(s)
    vals = [p.value for p in s.points]
    info = {"metric": name, "unit": s.unit, "latest": vals[-1], "median": round(statistics.median(vals), 4),
            "anomaly": None}
    meta = {"metric": name, "unit": s.unit, "series": downsample(s)}
    if a:
        info["anomaly"] = {"onset": a.onset.isoformat(), "end": a.end.isoformat() if a.end else None, "baseline": a.baseline,
                           "peak": a.peak, "shape": a.shape, "direction": a.direction}
        meta.update(info["anomaly"], ratio=a.ratio)
        return info, EvidenceDraft(timestamp=a.onset, end_timestamp=a.end, source=source, service=service, type=ET.METRIC_ANOMALY,
                                   content=f"{service} {name} {a.describe(s.unit)}", metadata=meta, signal=name)
    meta["median"] = info["median"]
    return info, EvidenceDraft(timestamp=end, source=source, service=service, type=ET.METRIC_NORMAL,
                               content=f"{service} {name} stable (median {info['median']:g} {s.unit}); no anomaly in window",
                               metadata=meta, signal=name)


# ----------------------------------------------------------------------------- telemetry

class NoArgs(BaseModel):
    pass


def get_service_topology(ctx: ToolContext, a: NoArgs) -> ToolOutput:
    topo = ctx.providers.telemetry.topology()
    return ToolOutput(data={"services": topo.services}, summary=f"{len(topo.services)} components in topology")


class MetricsArgs(BaseModel):
    service: str
    metrics: list[str] = Field(default_factory=lambda: list(GOLDEN), description="Metric names, e.g. http.latency_p95_ms")
    start: datetime | None = None
    end: datetime | None = None


def query_metrics(ctx: ToolContext, a: MetricsArgs) -> ToolOutput:
    start, end = _win(ctx, a.start, a.end)
    available = {n for (_, n) in ctx.providers.telemetry.list_metrics(a.service)}
    if not available:
        raise ToolError(f"no metrics for service {a.service!r}")
    out, ev = [], []
    for name in a.metrics:
        if name not in available:
            out.append({"metric": name, "available": False})
            continue
        info, e = _metric_evidence(ctx, a.service, name, start, end, "metrics")
        out.append(info)
        if e:
            ev.append(e)
    anomalous = [o["metric"] for o in out if o.get("anomaly")]
    return ToolOutput(data={"service": a.service, "metrics": out, "available_metrics": sorted(available)}, evidence=ev,
                      summary=f"{a.service}: {len(anomalous)} anomalous of {len(out)} ({', '.join(anomalous) or 'none'})")


class LogArgs(BaseModel):
    service: str | None = None
    level: Literal["DEBUG", "INFO", "WARN", "ERROR"] | None = "WARN"
    query: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    limit: int = Field(2000, le=5000)


def search_logs(ctx: ToolContext, a: LogArgs) -> ToolOutput:
    start, end = _win(ctx, a.start, a.end)
    recs, total = ctx.providers.telemetry.search_logs(start, end, a.service, a.level, a.query, a.limit)
    clusters = cluster_logs(recs)
    bg_cutoff = ctx.window_start + timedelta(minutes=15)
    ev = []
    for c in clusters[:15]:
        if c.count < 3 and not a.query:
            continue
        background = c.first_seen <= bg_cutoff
        ongoing = (ctx.window_end - c.last_seen) <= timedelta(minutes=6)
        txt = (f"{c.count}x {c.level} in {c.service}: \"{c.example[:140]}\" first seen {c.first_seen:%H:%M}"
               f"{' (pre-existing since start of window)' if background else ''}, ~{c.per_minute}/min")
        ev.append(EvidenceDraft(timestamp=c.first_seen, end_timestamp=None if ongoing else c.last_seen, source="logs",
                                service=c.service, type=ET.LOG_PATTERN, content=txt, signal=f"log:{c.family}",
                                metadata={"template": c.template, "family": c.family, "count": c.count, "level": c.level,
                                          "per_minute": c.per_minute, "background": background, "example": c.example,
                                          "first_seen": c.first_seen.isoformat(), "last_seen": c.last_seen.isoformat()}))
    return ToolOutput(data={"total_matches": total, "returned": len(recs), "clusters": [
        {"service": c.service, "level": c.level, "template": c.template, "count": c.count,
         "first_seen": c.first_seen.isoformat(), "last_seen": c.last_seen.isoformat()} for c in clusters[:20]]},
        evidence=ev, summary=f"{total} log lines matched, {len(clusters)} distinct patterns")


class TracesArgs(BaseModel):
    service: str
    endpoint: str | None = None
    start: datetime | None = None
    end: datetime | None = None


def get_traces(ctx: ToolContext, a: TracesArgs) -> ToolOutput:
    start, end = _win(ctx, a.start, a.end)
    traces = ctx.providers.telemetry.get_traces(a.service, start, end, a.endpoint, 0, limit=10_000)
    if not traces:
        return ToolOutput(data={"traces": []}, summary="no traces found")
    traces.sort(key=lambda tr: tr.start)
    ev, endpoints = [], {}
    cutoff = ctx.window_start + timedelta(minutes=20)
    for tr in traces:
        endpoints.setdefault(tr.endpoint, []).append(tr)
    summaries = []
    for ep, trs in endpoints.items():
        base = [tr for tr in trs if tr.start < cutoff] or trs[:3]
        stats: dict[tuple[str, str], list[float]] = {}
        for tr in base:
            for sp in tr.spans[1:]:
                stats.setdefault((sp.service, sp.operation), []).append(sp.duration_ms)
        base_mean = {k: statistics.mean(v) for k, v in stats.items()}
        recent = trs[-10:]
        best = None
        for key, bmean in base_mean.items():
            rec_d = [sp.duration_ms for tr in recent for sp in tr.spans[1:] if (sp.service, sp.operation) == key]
            if not rec_d:
                continue
            rmean = statistics.mean(rec_d)
            share = rmean / max(statistics.mean([tr.duration_ms for tr in recent]), 1)
            if rmean > 3 * bmean and rmean - bmean > 200 and (best is None or rmean - bmean > best[2] - best[1]):
                best = (key, bmean, rmean, share)
        p95_recent = sorted(tr.duration_ms for tr in recent)[int(len(recent) * 0.95) - 1] if recent else 0
        summaries.append({"endpoint": ep, "traces": len(trs), "recent_p95_ms": round(p95_recent, 1),
                          "slowest_trace_id": max(recent, key=lambda tr: tr.duration_ms).trace_id})
        if best:
            (svc, op), bmean, rmean, share = best
            onset = next((tr.start for tr in trs for sp in tr.spans[1:]
                          if (sp.service, sp.operation) == (svc, op) and sp.duration_ms > 3 * bmean), trs[-1].start)
            kind = TOPOLOGY.services.get(svc, {}).get("kind", "service")
            fam = {"database": "trace:db", "cache": "trace:cache", "third_party": "trace:dependency"}.get(kind, "trace:dependency")
            ev.append(EvidenceDraft(timestamp=onset, source="traces", service=svc, type=ET.TRACE_HOTSPOT, signal=fam,
                                    content=f"In recent {ep} traces, span '{op}' on {svc} averages {rmean:,.0f}ms (baseline {bmean:,.0f}ms), "
                                            f"{min(share, 1) * 100:.0f}% of request time; first slow at {onset:%H:%M}",
                                    metadata={"endpoint": ep, "operation": op, "baseline_ms": round(bmean, 1),
                                              "recent_ms": round(rmean, 1), "share": round(min(share, 1), 3),
                                              "example_trace": summaries[-1]["slowest_trace_id"]}))
        else:
            ev.append(EvidenceDraft(timestamp=end, source="traces", service=a.service, type=ET.METRIC_NORMAL, signal="trace:none",
                                    content=f"{ep}: no span regressed >3x vs baseline in recent traces (recent p95 {p95_recent:,.0f}ms)",
                                    metadata={"endpoint": ep}))
    return ToolOutput(data={"endpoints": summaries}, evidence=ev, summary=f"analysed {len(traces)} traces across {len(endpoints)} endpoints")


class TraceIdArgs(BaseModel):
    trace_id: str


def get_trace(ctx: ToolContext, a: TraceIdArgs) -> ToolOutput:
    tr = ctx.providers.telemetry.get_trace(a.trace_id)
    if not tr:
        raise ToolError(f"trace {a.trace_id} not found")
    return ToolOutput(data=tr.model_dump(mode="json"), summary=f"{tr.endpoint} {tr.duration_ms:,.0f}ms, {len(tr.spans)} spans")


# ----------------------------------------------------------------------------- git / code

class DeployArgs(BaseModel):
    service: str | None = None
    start: datetime | None = None
    end: datetime | None = None


def get_recent_deployments(ctx: ToolContext, a: DeployArgs) -> ToolOutput:
    start, end = _win(ctx, a.start, a.end)
    deps = ctx.providers.git.list_deployments(start, end, a.service)
    ev = [EvidenceDraft(timestamp=d.completed_at, source="deploys", service=d.service, type=ET.DEPLOYMENT, signal="deploy",
                        content=f"{d.service} {d.version} ({d.id}) deployed {d.started_at:%H:%M}–{d.completed_at:%H:%M} by {d.author}, "
                                f"commits {', '.join(d.commit_shas)}",
                        metadata={"deploy_id": d.id, "version": d.version, "started_at": d.started_at.isoformat(),
                                  "completed_at": d.completed_at.isoformat(), "commits": d.commit_shas}) for d in deps]
    return ToolOutput(data={"deployments": [d.model_dump(mode="json") for d in deps]}, evidence=ev,
                      summary=f"{len(deps)} deployment(s) in window")


class CommitsArgs(BaseModel):
    service: str | None = None
    start: datetime | None = None
    end: datetime | None = None


def list_commits(ctx: ToolContext, a: CommitsArgs) -> ToolOutput:
    start, end = _win(ctx, a.start - timedelta(hours=2) if a.start else None, a.end)
    commits = ctx.providers.git.list_commits(start, end, a.service)
    return ToolOutput(data={"commits": [{"sha": c.sha, "ts": c.ts.isoformat(), "service": c.service, "message": c.message,
                                         "files": [f.path for f in c.files]} for c in commits]},
                      summary=f"{len(commits)} commit(s)")


class CommitArgs(BaseModel):
    sha: str


def inspect_commit(ctx: ToolContext, a: CommitArgs) -> ToolOutput:
    c = ctx.providers.git.get_commit(a.sha)
    if not c:
        raise ToolError(f"commit {a.sha} not found")
    diff = "\n".join(f"--- {f.path}\n{f.diff}" for f in c.files)
    risks = code_risks(diff)
    deploy = next((d for d in ctx.providers.git.list_deployments(ctx.window_start - timedelta(hours=6), ctx.window_end)
                   if c.sha in d.commit_shas), None)
    when = deploy.completed_at if deploy else c.ts
    risk_txt = "; ".join(r[1] for r in risks) if risks else "no risky patterns detected (cosmetic/low-risk change)"
    ev = EvidenceDraft(timestamp=when, source="git", service=c.service, type=ET.CODE_CHANGE,
                       signal=f"code:{risks[0][0]}" if risks else "code:none",
                       content=f"Commit {c.sha} \"{c.message}\"{f' (live since {deploy.completed_at:%H:%M} in {deploy.version})' if deploy else ' (not deployed)'}: {risk_txt}",
                       metadata={"sha": c.sha, "message": c.message, "risks": [r[0] for r in risks], "diff": diff[:1500],
                                 "deploy_id": deploy.id if deploy else None, "author": c.author})
    return ToolOutput(data={"sha": c.sha, "message": c.message, "author": c.author, "diff": diff[:3000],
                            "risks": [r[1] for r in risks], "deployed_in": deploy.id if deploy else None},
                      evidence=[ev], summary=f"{c.sha}: {risk_txt}")


class SearchArgs(BaseModel):
    query: str


def search_repository(ctx: ToolContext, a: SearchArgs) -> ToolOutput:
    hits = ctx.providers.git.search_code(a.query)
    return ToolOutput(data={"matches": hits[:20]}, summary=f"{len(hits)} match(es) for {a.query!r}")


# ----------------------------------------------------------------------------- database / cache

class DbArgs(BaseModel):
    database: str = "orders-db"


def query_database_health(ctx: ToolContext, a: DbArgs) -> ToolOutput:
    h = ctx.providers.database.health(a.database, ctx.window_start, ctx.window_end)
    if not h["series"]:
        raise ToolError(f"unknown database {a.database!r}")
    out, ev = [], []
    for name in h["series"]:
        info, e = _metric_evidence(ctx, a.database, name, ctx.window_start, ctx.window_end, "database")
        out.append(info)
        if e:
            ev.append(e)
    snaps = h["client_snapshots"]
    if len(snaps) >= 2:
        first, last = snaps[0]["clients"], snaps[-1]["clients"]
        ts = ctx.window_start + timedelta(minutes=snaps[-1]["minute"])
        growth = sorted(((app, n, first.get(app, 0)) for app, n in last.items()), key=lambda x: -(x[1] - x[2]))
        top = growth[0]
        ev.append(EvidenceDraft(timestamp=ts, source="database", service=a.database, type=ET.DB_STATE, signal="db.clients",
                                content=f"{a.database} connections by client at {ts:%H:%M}: " + ", ".join(f"{app}={n} (was {b})" for app, n, b in growth[:4])
                                        + f"; largest increase: {top[0]} (+{top[1] - top[2]})",
                                metadata={"before": first, "after": last, "top_client": top[0]}))
    return ToolOutput(data={"database": a.database, "metrics": out, "max_connections": h["max_connections"],
                            "client_snapshots": snaps}, evidence=ev,
                      summary=f"{a.database}: {sum(1 for o in out if o.get('anomaly'))} anomalous metrics")


def get_slow_queries(ctx: ToolContext, a: DbArgs) -> ToolOutput:
    qs = ctx.providers.database.slow_queries(a.database, ctx.window_start, ctx.window_end)
    groups: dict[str, list] = {}
    for q in qs:
        groups.setdefault(q.query, []).append(q)
    ev = [EvidenceDraft(timestamp=g[0].ts, source="database", service=a.database, type=ET.DB_STATE, signal="db.slow_query",
                        content=f"Slow query on {a.database} since {g[0].ts:%H:%M}: `{qtext[:110]}` ~{g[-1].duration_ms:,.0f}ms × {g[-1].calls} calls; plan: {g[-1].plan[:120]}",
                        metadata={"query": qtext, "duration_ms": g[-1].duration_ms, "calls": g[-1].calls, "plan": g[-1].plan})
          for qtext, g in groups.items()]
    if not ev:
        ev.append(EvidenceDraft(timestamp=ctx.window_end, source="database", service=a.database, type=ET.METRIC_NORMAL,
                                signal="db.slow_query", content=f"No queries above slow-query threshold on {a.database} in window"))
    return ToolOutput(data={"slow_queries": [q.model_dump(mode="json") for q in qs]}, evidence=ev, summary=f"{len(groups)} slow query pattern(s)")


class CacheArgs(BaseModel):
    cache: str = "redis-cache"


def query_redis_health(ctx: ToolContext, a: CacheArgs) -> ToolOutput:
    h = ctx.providers.cache.health(a.cache, ctx.window_start, ctx.window_end)
    if not h["series"]:
        raise ToolError(f"unknown cache {a.cache!r}")
    out, ev = [], []
    for name in h["series"]:
        info, e = _metric_evidence(ctx, a.cache, name, ctx.window_start, ctx.window_end, "cache")
        out.append(info)
        if e:
            ev.append(e)
    for note in h["notes"]:
        sig = "cache.keyspace" if "ttl" in note.lower() else "cache.host"
        ev.append(EvidenceDraft(timestamp=ctx.window_end, source="cache", service=a.cache, type=ET.CACHE_STATE, signal=sig,
                                content=f"{a.cache}: {note}", metadata={"note": note}))
    return ToolOutput(data={"cache": a.cache, "metrics": out, "notes": h["notes"]}, evidence=ev,
                      summary=f"{a.cache}: {sum(1 for o in out if o.get('anomaly'))} anomalous metrics")


# ----------------------------------------------------------------------------- infrastructure

class ServiceArgs(BaseModel):
    service: str


def inspect_container_metrics(ctx: ToolContext, a: ServiceArgs) -> ToolOutput:
    out, ev = [], []
    for name in ("container.cpu_pct", "container.memory_mb"):
        info, e = _metric_evidence(ctx, a.service, name, ctx.window_start, ctx.window_end, "containers")
        out.append(info)
        if e:
            ev.append(e)
    events = ctx.providers.infrastructure.container_events(a.service, ctx.window_start, ctx.window_end)
    by_reason: dict[str, list] = {}
    for e in events:
        by_reason.setdefault(e.reason, []).append(e)
    for reason, es in by_reason.items():
        ev.append(EvidenceDraft(timestamp=es[0].ts, source="containers", service=a.service, type=ET.CONTAINER_EVENT,
                                signal=f"container:{reason}",
                                content=f"{len(es)}x {reason} on {a.service} pods, first at {es[0].ts:%H:%M}: {es[0].detail}",
                                metadata={"reason": reason, "count": len(es), "times": [x.ts.isoformat() for x in es]}))
    if all(o.get("available") is False for o in out) and not events:
        raise ToolError(f"no container data for {a.service!r}")
    return ToolOutput(data={"service": a.service, "metrics": out, "events": [e.model_dump(mode="json") for e in events]},
                      evidence=ev, summary=f"{a.service}: {len(events)} container event(s)")


def inspect_environment(ctx: ToolContext, a: ServiceArgs) -> ToolOutput:
    current, changes = ctx.providers.infrastructure.env_history(a.service, ctx.window_start, ctx.window_end)
    if not current and not changes:
        raise ToolError(f"no environment for {a.service!r}")
    ev = [EvidenceDraft(timestamp=c.ts, source="environment", service=a.service, type=ET.CONFIG_CHANGE, signal=f"config:{c.key}",
                        content=f"{a.service} {c.key} changed {c.old!r} → {c.new!r} at {c.ts:%H:%M} by {c.actor}",
                        metadata={"key": c.key, "old": c.old, "new": c.new, "actor": c.actor}) for c in changes]
    if not changes:
        ev.append(EvidenceDraft(timestamp=ctx.window_end, source="environment", service=a.service, type=ET.METRIC_NORMAL,
                                signal="config:none", content=f"No runtime configuration changes for {a.service} in window"))
    redacted = {k: ("***" if any(s in k for s in ("SECRET", "KEY", "TOKEN", "PASSWORD")) else v) for k, v in current.items()}
    return ToolOutput(data={"service": a.service, "current": redacted, "changes": [c.model_dump(mode="json") for c in changes]},
                      evidence=ev, summary=f"{a.service}: {len(changes)} config change(s)")


class DependencyArgs(BaseModel):
    name: str


def get_dependency_status(ctx: ToolContext, a: DependencyArgs) -> ToolOutput:
    st = ctx.providers.infrastructure.dependency_status(a.name, ctx.window_start, ctx.window_end)
    if not st["series"]:
        raise ToolError(f"unknown dependency {a.name!r}")
    out, ev = [], []
    for name in st["series"]:
        info, e = _metric_evidence(ctx, a.name, name, ctx.window_start, ctx.window_end, "dependencies")
        out.append(info)
        if e:
            ev.append(e)
    for p in st["status_page"]:
        ts = ctx.window_start + timedelta(minutes=p["posted_minute"])
        ev.append(EvidenceDraft(timestamp=ts, source="dependencies", service=a.name, type=ET.DEPENDENCY_STATE, signal="dependency.status_page",
                                content=f"{a.name} status page at {ts:%H:%M}: {p['title']} ({p['status']})", metadata=p))
    return ToolOutput(data={"dependency": a.name, "kind": st["kind"], "metrics": out, "status_page": st["status_page"]},
                      evidence=ev, summary=f"{a.name}: {sum(1 for o in out if o.get('anomaly'))} anomalous metrics, "
                                           f"{len(st['status_page'])} status-page post(s)")


class QueueArgs(BaseModel):
    queue: str = "order-events"


def get_queue_status(ctx: ToolContext, a: QueueArgs) -> ToolOutput:
    out, ev = [], []
    for name in ("queue.depth", "queue.consumer_count"):
        info, e = _metric_evidence(ctx, a.queue, name, ctx.window_start, ctx.window_end, "queues")
        out.append(info)
        if e:
            ev.append(e)
    if all(o.get("available") is False for o in out):
        raise ToolError(f"unknown queue {a.queue!r}")
    return ToolOutput(data={"queue": a.queue, "metrics": out}, evidence=ev, summary=f"{a.queue}: depth/consumers inspected")


class InfraEventsArgs(BaseModel):
    component: str | None = None


def get_infra_events(ctx: ToolContext, a: InfraEventsArgs) -> ToolOutput:
    evs = ctx.providers.infrastructure.infra_events(ctx.window_start, ctx.window_end, a.component)
    ev = [EvidenceDraft(timestamp=e.ts, source="infrastructure", service=e.component, type=ET.INFRA_EVENT, signal=f"infra:{e.kind}",
                        content=f"{e.ts:%H:%M} {e.component}: {e.detail}", metadata={"kind": e.kind}) for e in evs]
    return ToolOutput(data={"events": [e.model_dump(mode="json") for e in evs]}, evidence=ev, summary=f"{len(evs)} infrastructure event(s)")


# ----------------------------------------------------------------------------- registry & toolsets

REGISTRY: dict[str, ToolSpec] = {s.name: s for s in [
    ToolSpec("get_service_topology", "Return the service dependency graph.", NoArgs, get_service_topology, "telemetry"),
    ToolSpec("query_metrics", "Query metric time series for one service and detect anomalies (onset, peak, recovery).", MetricsArgs, query_metrics, "telemetry"),
    ToolSpec("search_logs", "Search logs (minimum level, optional text query, optional service) and cluster them into patterns with first/last-seen times.", LogArgs, search_logs, "telemetry"),
    ToolSpec("get_traces", "Analyse distributed traces for a service; finds spans that regressed vs baseline.", TracesArgs, get_traces, "telemetry"),
    ToolSpec("get_trace", "Fetch one distributed trace with all spans.", TraceIdArgs, get_trace, "telemetry"),
    ToolSpec("get_recent_deployments", "List deployments that completed in the investigation window.", DeployArgs, get_recent_deployments, "git"),
    ToolSpec("list_commits", "List commits for a service.", CommitsArgs, list_commits, "git"),
    ToolSpec("inspect_commit", "Show a commit's diff with automated risk analysis and when it went live.", CommitArgs, inspect_commit, "git"),
    ToolSpec("search_repository", "Full-text search over recent code changes.", SearchArgs, search_repository, "git"),
    ToolSpec("query_database_health", "Database pool utilisation, connections by client, latency, deadlocks, replica lag.", DbArgs, query_database_health, "database"),
    ToolSpec("get_slow_queries", "Slow-query log with execution plans.", DbArgs, get_slow_queries, "database"),
    ToolSpec("query_redis_health", "Redis latency, hit rate, evictions, memory and keyspace notes.", CacheArgs, query_redis_health, "cache"),
    ToolSpec("inspect_container_metrics", "Container CPU/memory and lifecycle events (OOMKilled, CrashLoopBackOff, scaling).", ServiceArgs, inspect_container_metrics, "infrastructure"),
    ToolSpec("inspect_environment", "Current runtime configuration and change history for a service (secrets redacted).", ServiceArgs, inspect_environment, "infrastructure"),
    ToolSpec("get_dependency_status", "Latency/error/request-rate and status-page posts for a third-party or infrastructure dependency (e.g. stripe-api, coredns).", DependencyArgs, get_dependency_status, "infrastructure"),
    ToolSpec("get_queue_status", "Queue depth and consumer count.", QueueArgs, get_queue_status, "infrastructure"),
    ToolSpec("get_infra_events", "Infrastructure change/maintenance events (autoscaling, node drains, config maps, campaigns).", InfraEventsArgs, get_infra_events, "infrastructure"),
]}

TOOLSETS: dict[str, set[str]] = {
    "code_investigator": {"get_recent_deployments", "list_commits", "inspect_commit", "search_repository"},
    "telemetry_investigator": {"get_service_topology", "query_metrics", "search_logs", "get_traces", "get_trace"},
    "infrastructure_investigator": {"query_database_health", "get_slow_queries", "query_redis_health", "inspect_container_metrics",
                                    "inspect_environment", "get_dependency_status", "get_queue_status", "get_infra_events"},
}
TOOLSETS["generalist"] = set().union(*TOOLSETS.values())  # single-agent baseline gets everything
# The critic has no data tools of its own: it *requests* evidence, which is routed to the owning specialist.
TOOLSETS["critic"] = set()

TOOL_OWNER = {tool: agent for agent, tools in TOOLSETS.items() if agent not in ("generalist", "critic") for tool in tools}
