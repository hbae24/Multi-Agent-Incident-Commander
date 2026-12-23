"""Deterministic reasoning over evidence.

This module holds the *checkable* parts of an investigation:
  * symptom detection (where and when users started hurting),
  * rule-based hypothesis generation (the offline/heuristic reasoner),
  * the naive correlation ranker (what a system without a critic does),
  * the critic's hard checks (timeline, persistence, expected signals, upstream explanation),
  * root-cause assembly (causal chain from evidence, rejected alternatives).

In LLM mode the model proposes hypotheses and writes verdicts, but the timeline/persistence checks
here are still computed and enforced: they are facts about timestamps, not matters of opinion.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, timedelta

from ..domain.models import (CausalLink, CriticReport, CriticVerdict, Evidence, EvidenceRequest, EvidenceType as ET,
                             Hypothesis, HypothesisStatus as HS, RejectedAlternative, RootCause)
from ..domain.taxonomy import CAN_CAUSE, HUMAN_LABEL, MECHANISM_SPECIFIC, RootCauseCategory as C
from ..scenarios.builder import TOPOLOGY

TOL = timedelta(minutes=2)
USER_FACING = {"http.latency_p95_ms", "http.error_rate", "worker.throughput_per_min"}


class EvidenceIndex:
    def __init__(self, evidence: Iterable[Evidence]):
        self.all = list(evidence)
        self.by_id = {e.id: e for e in self.all}

    def find(self, *, type: ET | None = None, service: str | None = None, signal: str | None = None,
             prefix: str | None = None) -> list[Evidence]:
        return [e for e in self.all if (type is None or e.type == type) and (service is None or e.service == service)
                and (signal is None or e.signal == signal) and (prefix is None or e.signal.startswith(prefix))]

    def anomaly(self, service: str, signal: str) -> Evidence | None:
        hits = self.find(type=ET.METRIC_ANOMALY, service=service, signal=signal)
        return min(hits, key=lambda e: e.timestamp) if hits else None

    def normal(self, service: str, signal: str) -> Evidence | None:
        hits = self.find(type=ET.METRIC_NORMAL, service=service, signal=signal)
        return hits[0] if hits else None

    def logs(self, family: str, service: str | None = None, include_background: bool = False) -> list[Evidence]:
        return [e for e in self.find(type=ET.LOG_PATTERN, signal=f"log:{family}", service=service)
                if include_background or not e.metadata.get("background")]

    def anomalies(self) -> list[Evidence]:
        return self.find(type=ET.METRIC_ANOMALY)


# ----------------------------------------------------------------------------- symptom

def detect_symptom(idx: EvidenceIndex, entry_service: str) -> dict | None:
    def ok(e: Evidence) -> bool:
        return e.metadata.get("shape") != "transient"
    cands = [e for e in idx.anomalies() if e.service == entry_service and e.signal in USER_FACING and ok(e)]
    if not cands:
        user = {s for s, m in TOPOLOGY.services.items() if m["kind"] in ("service", "worker")}
        cands = [e for e in idx.anomalies() if e.service in user and e.signal in USER_FACING and ok(e)]
    if not cands:
        return None
    first = min(cands, key=lambda e: e.timestamp)
    return {"onset": first.timestamp.isoformat(), "service": first.service, "signal": first.signal,
            "evidence_ids": [e.id for e in sorted(cands, key=lambda e: e.timestamp)][:4], "description": first.content}


def symptom_onset(symptom: dict | None) -> datetime | None:
    return datetime.fromisoformat(symptom["onset"]) if symptom else None


# ----------------------------------------------------------------------------- hypothesis rules

def _h(cat: C, comp: str, statement: str, trigger: datetime | None, support: list[Evidence], conf: float,
       end: datetime | None = None) -> Hypothesis:
    support = [e for e in support if e is not None]
    return Hypothesis(id=f"h-{cat.value}-{comp}", category=cat, component=comp, statement=statement, trigger_time=trigger,
                      trigger_end=end, supporting_evidence=list(dict.fromkeys(e.id for e in support)),
                      proposed_by=sorted({e.collected_by for e in support}), confidence=min(conf, 0.95))


def _dep_from_message(msg: str) -> str | None:
    msg = msg.lower()
    for name, meta in TOPOLOGY.services.items():
        if meta["kind"] in ("third_party", "service") and (name in msg or name.split("-")[0] in msg):
            return name
    return None


def generate_hypotheses(evidence: Iterable[Evidence], entry_service: str) -> list[Hypothesis]:
    """Rule-based candidate generation. Broad on purpose: the critic's job is to prune."""
    idx = EvidenceIndex(evidence)
    hs: list[Hypothesis] = []

    # --- cache / redis
    rl = idx.anomaly("redis-cache", "redis.latency_p99_ms")
    hr = idx.anomaly("redis-cache", "cache.hit_rate")
    host = idx.find(signal="cache.host")
    keyspace = idx.find(signal="cache.keyspace")
    rebuild = idx.logs("cache_miss")
    if rl:
        hs.append(_h(C.REDIS_DEGRADATION, "redis-cache", f"Redis latency degraded ({rl.content}); cache misses push load downstream.",
                     rl.timestamp, [rl, hr, *host], 0.6 + (0.15 if hr else 0) + (0.1 if host else 0), rl.end_timestamp))
    if hr and hr.metadata.get("direction") == "down":
        hs.append(_h(C.CACHE_STAMPEDE, "redis-cache", "Cache hit rate collapsed while many keys were rebuilt concurrently from the database.",
                     hr.timestamp, [hr, *keyspace, *rebuild[:1]], 0.45 + (0.25 if keyspace else 0) + (0.15 if rebuild else 0), hr.end_timestamp))

    # --- database
    unavailable = idx.anomaly("orders-db", "db.available")
    if unavailable and unavailable.metadata.get("peak", 1) == 0:
        callers = idx.logs("connection_refused", "checkout-service", include_background=True)
        hs.append(_h(C.DEPENDENCY_FAILURE, "orders-db",
                     "Database reachability probe failed; checkout depends on orders-db.",
                     unavailable.timestamp, [unavailable, *callers[:2]], 0.65 + (0.15 if callers else 0),
                     unavailable.end_timestamp))
    pool = idx.anomaly("orders-db", "db.pool_utilization")
    clients = idx.find(signal="db.clients")
    pool_logs = idx.logs("pool")
    if pool and pool.metadata.get("peak", 0) >= 0.95:
        top = clients[0].metadata.get("top_client") if clients else None
        hs.append(_h(C.DB_POOL_EXHAUSTION, "orders-db", f"orders-db connection pool saturated{f' (largest new client: {top})' if top else ''}; requests wait for connections.",
                     pool.timestamp, [pool, *clients, *pool_logs[:2]], 0.55 + (0.15 if pool_logs else 0) + (0.1 if clients else 0), pool.end_timestamp))
    hot = [e for e in idx.find(type=ET.TRACE_HOTSPOT, signal="trace:db")]
    slow = [e for e in idx.find(type=ET.DB_STATE, signal="db.slow_query")]
    qlat = idx.anomaly("orders-db", "db.query_latency_p95_ms")
    if hot or slow:
        trig = min([e.timestamp for e in hot + slow] + ([qlat.timestamp] if qlat else []))
        hs.append(_h(C.SLOW_QUERY, "orders-db", "A specific SQL query became slow and dominates request time.",
                     trig, [*hot, *slow, qlat], 0.45 + (0.2 if hot else 0) + (0.2 if slow else 0)))
    dl = idx.anomaly("orders-db", "db.deadlocks_per_min")
    dl_logs = idx.logs("deadlock")
    lock_code = idx.find(signal="code:lock_order")
    if dl or dl_logs:
        trig = min([e.timestamp for e in ([dl] if dl else []) + dl_logs])
        hs.append(_h(C.DB_DEADLOCK, "orders-db", "Conflicting lock order between writers causes deadlocks and rolled-back transactions.",
                     trig, [dl, *dl_logs[:2], *lock_code], 0.5 + (0.2 if dl and dl_logs else 0) + (0.15 if lock_code else 0)))
    lag = idx.anomaly("orders-db-replica", "db.replica_lag_s")
    if lag:
        infra = [e for e in idx.find(type=ET.INFRA_EVENT, service="orders-db-replica")]
        hs.append(_h(C.REPLICA_LAG, "orders-db-replica", f"Read replica lag ({lag.content}) serves stale data.",
                     lag.timestamp, [lag, *infra, *idx.logs("stale_read")[:1]], 0.65 + (0.15 if infra else 0)))

    # --- containers
    for e in idx.find(type=ET.METRIC_ANOMALY, signal="container.memory_mb"):
        if e.metadata.get("direction") == "up" and e.metadata.get("shape") == "gradual":
            code = [c for c in idx.find(signal="code:unbounded_cache") if c.service == e.service]
            hs.append(_h(C.MEMORY_LEAK, e.service, f"{e.service} memory grows steadily without plateau, consistent with a leak.",
                         e.timestamp, [e, *code, *idx.logs("gc", e.service)[:1]], 0.6 + (0.2 if code else 0)))
    for e in idx.find(type=ET.CONTAINER_EVENT, signal="container:OOMKilled"):
        mem = idx.anomaly(e.service, "container.memory_mb")
        sudden = mem is not None and mem.metadata.get("shape") != "gradual"
        cfg = [i for i in idx.find(type=ET.INFRA_EVENT, service=e.service) if "memory" in i.content.lower()]
        hs.append(_h(C.OOM_KILLED, e.service, f"{e.service} containers are being OOMKilled ({e.metadata.get('count')}x).",
                     e.timestamp, [e, mem, *cfg], 0.5 + (0.1 if sudden else 0) + (0.15 if cfg else 0)))
    for e in idx.find(type=ET.CONTAINER_EVENT, signal="container:CrashLoopBackOff"):
        hs.append(_h(C.CONTAINER_CRASH, e.service, f"{e.service} is crash-looping.", e.timestamp, [e], 0.35))
    for e in idx.find(type=ET.METRIC_ANOMALY, signal="container.cpu_pct"):
        if e.metadata.get("peak", 0) >= 90:
            hs.append(_h(C.CPU_SATURATION, e.service, f"{e.service} CPU saturated ({e.content}).", e.timestamp, [e], 0.45))
    dbcpu = idx.anomaly("orders-db", "db.cpu_pct")
    if dbcpu and dbcpu.metadata.get("peak", 0) >= 90:
        hs.append(_h(C.CPU_SATURATION, "orders-db", f"orders-db CPU saturated ({dbcpu.content}).", dbcpu.timestamp, [dbcpu], 0.35))

    # --- traffic
    for svc in dict.fromkeys(["web-gateway", entry_service]):
        rps = idx.anomaly(svc, "http.rps")
        if rps and rps.metadata.get("direction") == "up" and rps.metadata.get("ratio", 1) >= 1.8:
            camp = [e for e in idx.find(type=ET.INFRA_EVENT) if e.metadata.get("kind") == "campaign"]
            hs.append(_h(C.TRAFFIC_SPIKE, svc, f"Inbound traffic surged at {svc} ({rps.content}).", rps.timestamp,
                         [rps, *camp], 0.55 + (0.15 if camp else 0)))

    # --- dependencies
    for name, meta in TOPOLOGY.services.items():
        if meta["kind"] != "third_party":
            continue
        dlat = idx.anomaly(name, "dependency.latency_p95_ms")
        derr = idx.anomaly(name, "dependency.error_rate")
        if dlat and dlat.metadata.get("shape") != "transient":
            tr = [e for e in idx.find(type=ET.TRACE_HOTSPOT, signal="trace:dependency") if e.service == name]
            sp = idx.find(service=name, signal="dependency.status_page")
            hs.append(_h(C.THIRD_PARTY_DEGRADATION, name, f"Third-party {name} degraded ({dlat.content}).", dlat.timestamp,
                         [dlat, derr, *tr, *sp], 0.55 + (0.15 if tr else 0) + (0.1 if sp else 0) + (0.05 if derr else 0)))
        elif derr:
            hs.append(_h(C.THIRD_PARTY_DEGRADATION, name, f"Third-party {name} is returning errors ({derr.content}).", derr.timestamp,
                         [derr], 0.35))
        else:
            tr = [e for e in idx.find(type=ET.TRACE_HOTSPOT, signal="trace:dependency") if e.service == name]
            if tr:
                hs.append(_h(C.THIRD_PARTY_DEGRADATION, name, f"Calls to {name} dominate slow traces ({tr[0].content}).",
                             tr[0].timestamp, tr, 0.5))
    rate_logs = idx.logs("429")
    if rate_logs:
        first = min(rate_logs, key=lambda e: e.timestamp)
        dep = _dep_from_message(first.metadata.get("example", "")) or first.service
        rr = idx.anomaly(dep, "dependency.request_rate") if dep else None
        hs.append(_h(C.RATE_LIMITING, dep, f"Calls to {dep} are being rejected with HTTP 429 (rate limited).", first.timestamp,
                     [*rate_logs[:2], rr, idx.anomaly(dep, "dependency.error_rate")],
                     0.55 + (0.15 if rr and rr.metadata.get("direction") == "up" else 0)))
    dns_logs = idx.logs("dns")
    dns_err = idx.anomaly("coredns", "dns.error_rate")
    if dns_logs or dns_err:
        trig = min(e.timestamp for e in dns_logs + ([dns_err] if dns_err else []))
        hs.append(_h(C.DNS_FAILURE, "coredns", "DNS lookups are failing, so services cannot resolve their dependencies.", trig,
                     [dns_err, *dns_logs[:2], *idx.find(type=ET.INFRA_EVENT, service="coredns")], 0.6 + (0.2 if dns_logs and dns_err else 0)))
    refused = idx.logs("connection_refused")
    for e in refused:
        target = _dep_from_message(e.metadata.get("example", ""))
        if target and target != e.service:
            hs.append(_h(C.DEPENDENCY_FAILURE, target, f"{target} is unavailable to its callers (connection refused).", e.timestamp, [e], 0.4))
    for e in idx.logs("timeout"):
        if e.metadata.get("level") == "ERROR":
            hs.append(_h(C.NETWORK_TIMEOUT, e.service, f"Requests from {e.service} are timing out.", e.timestamp, [e], 0.25))

    # --- queues
    qd = idx.anomaly("order-events", "queue.depth")
    if qd:
        cc = idx.anomaly("order-events", "queue.consumer_count")
        hs.append(_h(C.QUEUE_BACKLOG, "order-events", f"Queue backlog building ({qd.content}).", qd.timestamp,
                     [qd, cc, idx.anomaly("order-worker", "worker.throughput_per_min")], 0.5 + (0.2 if cc else 0)))

    # --- retries
    retry_logs = [e for e in idx.logs("retry") if e.metadata.get("per_minute", 0) >= 3]
    retry_code = idx.find(signal="code:retry_policy")
    if retry_logs or retry_code:
        svc = (retry_code[0].service if retry_code else retry_logs[0].service)
        amp = [e for e in idx.find(type=ET.METRIC_ANOMALY, signal="http.rps") if e.service != svc and e.metadata.get("ratio", 1) >= 3]
        trig = min(e.timestamp for e in retry_logs) if retry_logs else retry_code[0].timestamp
        hs.append(_h(C.RETRY_STORM, svc, f"Aggressive retries from {svc} amplify load on a struggling dependency.", trig,
                     [*retry_code, *retry_logs[:2], *amp], 0.45 + (0.2 if retry_code else 0) + (0.15 if amp else 0)))

    # --- configuration
    for e in idx.find(type=ET.CONFIG_CHANGE):
        after = [a for a in idx.anomalies() if a.service == e.service and timedelta(0) <= a.timestamp - e.timestamp <= timedelta(minutes=5)]
        hs.append(_h(C.BAD_CONFIG, e.service, f"Runtime config change on {e.service}: {e.content}.", e.timestamp, [e, *after],
                     0.45 + (0.3 if after else 0)))
    for e in idx.find(type=ET.INFRA_EVENT):
        if e.metadata.get("kind") in ("resources_change", "autoscaler_config", "config_change"):
            hs.append(_h(C.BAD_CONFIG, e.service, f"Infrastructure configuration change on {e.service}.", e.timestamp, [e], 0.4))

    # --- deployments: always proposed when present, because humans and models both reach for them first
    for d in idx.find(type=ET.DEPLOYMENT):
        code = [c for c in idx.find(type=ET.CODE_CHANGE) if c.metadata.get("deploy_id") == d.metadata.get("deploy_id")]
        exc = [l for l in idx.logs("exception", d.service)
               if timedelta(minutes=-1) <= l.timestamp - d.timestamp <= timedelta(minutes=10)]
        versioned = [l for l in exc if d.metadata.get("version", "~") in l.metadata.get("example", "")]
        risky = [c for c in code if c.metadata.get("risks")]
        hs.append(_h(C.BAD_DEPLOYMENT, d.service, f"Deployment {d.metadata.get('version')} of {d.service} introduced a regression.",
                     d.timestamp, [d, *code, *exc], 0.35 + (0.25 if versioned else 0.1 if exc else 0) + (0.1 if risky else 0)))
    return merge_hypotheses(hs)


def merge_hypotheses(hs: Iterable[Hypothesis]) -> list[Hypothesis]:
    """Combine duplicates (same category + component) from different agents: union evidence, noisy-OR confidence."""
    out: dict[str, Hypothesis] = {}
    for h in hs:
        if h.id not in out:
            out[h.id] = h.model_copy(deep=True)
            continue
        m = out[h.id]
        m.supporting_evidence = list(dict.fromkeys(m.supporting_evidence + h.supporting_evidence))
        m.contradicting_evidence = list(dict.fromkeys(m.contradicting_evidence + h.contradicting_evidence))
        m.proposed_by = sorted(set(m.proposed_by) | set(h.proposed_by))
        m.confidence = round(min(0.95, max(m.confidence, h.confidence) + 0.1 * min(m.confidence, h.confidence)), 3)
        if h.trigger_time and (m.trigger_time is None or h.trigger_time < m.trigger_time):
            m.trigger_time = h.trigger_time
    return list(out.values())


# ----------------------------------------------------------------------------- naive ranking

def naive_score(h: Hypothesis, onset: datetime | None) -> float:
    """Evidence strength × temporal proximity to the symptom. No causal-order reasoning — that's the critic's job."""
    if onset is None or h.trigger_time is None:
        return h.confidence * 0.5
    gap = abs((h.trigger_time - onset).total_seconds()) / 60
    return h.confidence * math.exp(-gap / 15)


def rank_naive(hs: list[Hypothesis], onset: datetime | None) -> list[Hypothesis]:
    return sorted(hs, key=lambda h: naive_score(h, onset), reverse=True)


# ----------------------------------------------------------------------------- critic checks

EXPECTED_CHECK = {
    C.REDIS_DEGRADATION: [("redis-cache", "redis.latency_p99_ms")],
    C.CACHE_STAMPEDE: [("redis-cache", "cache.hit_rate")],
    C.DB_POOL_EXHAUSTION: [("orders-db", "db.pool_utilization")],
    C.THIRD_PARTY_DEGRADATION: [("{c}", "dependency.latency_p95_ms")],
    C.REPLICA_LAG: [("orders-db-replica", "db.replica_lag_s")],
    C.QUEUE_BACKLOG: [("order-events", "queue.depth")],
    C.MEMORY_LEAK: [("{c}", "container.memory_mb")],
    C.CPU_SATURATION: [("{c}", "container.cpu_pct")],
    C.TRAFFIC_SPIKE: [("web-gateway", "http.rps")],
}
REQUEST_FOR = {
    "redis.latency_p99_ms": ("infrastructure_investigator", "query_redis_health", lambda c: {}),
    "cache.hit_rate": ("infrastructure_investigator", "query_redis_health", lambda c: {}),
    "db.pool_utilization": ("infrastructure_investigator", "query_database_health", lambda c: {"database": "orders-db"}),
    "db.replica_lag_s": ("infrastructure_investigator", "query_database_health", lambda c: {"database": "orders-db-replica"}),
    "dependency.latency_p95_ms": ("infrastructure_investigator", "get_dependency_status", lambda c: {"name": c}),
    "queue.depth": ("infrastructure_investigator", "get_queue_status", lambda c: {"queue": "order-events"}),
    "container.memory_mb": ("infrastructure_investigator", "inspect_container_metrics", lambda c: {"service": c}),
    "container.cpu_pct": ("infrastructure_investigator", "inspect_container_metrics", lambda c: {"service": c}),
    "http.rps": ("telemetry_investigator", "query_metrics", lambda c: {"service": "web-gateway", "metrics": ["http.rps"]}),
}


def _expected(h: Hypothesis, idx: EvidenceIndex) -> tuple[str, str, list[EvidenceRequest]]:
    reqs: list[EvidenceRequest] = []
    checks = EXPECTED_CHECK.get(h.category)
    if not checks:
        return "n/a", "", reqs
    for comp, sig in checks:
        comp = comp.replace("{c}", h.component)
        if comp == "orders-db" and sig == "container.cpu_pct":
            sig = "db.cpu_pct"
        a = idx.anomaly(comp, sig)
        if a:
            if h.category == C.MEMORY_LEAK and a.metadata.get("shape") != "gradual":
                return "fail", f"memory change on {comp} is a step, not gradual growth (leaks grow steadily)", reqs
            if h.category == C.DB_POOL_EXHAUSTION and a.metadata.get("peak", 0) < 0.95:
                return "fail", f"pool utilisation peaked at {a.metadata.get('peak', 0):.0%}, not saturated", reqs
            continue
        n = idx.normal(comp, sig)
        if n:
            return "fail", f"expected {sig} anomaly on {comp}, but it was observed normal ({n.id})", reqs
        if idx.find(type=ET.TOOL_ERROR, service=comp):
            return "unknown", f"{sig} on {comp} could not be retrieved (tool error)", reqs
        if sig in REQUEST_FOR:
            agent, tool, args = REQUEST_FOR[sig]
            reqs.append(EvidenceRequest(agent=agent, tool=tool, args=args(comp), reason=f"verify {sig} on {comp} for {h.id}"))
        return "unknown", f"{sig} on {comp} not yet observed", reqs
    return "pass", "expected signals observed", reqs


def critic_review(hs: list[Hypothesis], evidence: Iterable[Evidence], symptom: dict | None, round_no: int,
                  max_rounds: int) -> tuple[list[Hypothesis], CriticReport]:
    """Try to disprove each hypothesis. Returns updated hypotheses and a structured report."""
    idx = EvidenceIndex(evidence)
    onset = symptom_onset(symptom)
    hs = [h.model_copy(deep=True) for h in hs]
    verdicts: list[CriticVerdict] = []
    requests: list[EvidenceRequest] = []
    sustained = [a for a in idx.anomalies() if a.metadata.get("shape") != "transient"]

    for h in hs:
        h.critic_notes = []
        checks: dict[str, str] = {}
        reasons: list[str] = []
        status = HS.SUPPORTED
        conf = h.confidence

        # 1. Did the cause begin before the symptom?
        if onset is None:
            checks["timeline"] = "unknown"
            reasons.append("no user-facing symptom detected in the window")
            status = HS.INCONCLUSIVE
        elif h.trigger_time is None:
            checks["timeline"] = "unknown"
        elif h.trigger_time > onset + TOL:
            mins = (h.trigger_time - onset).total_seconds() / 60
            checks["timeline"] = "fail"
            reasons.append(f"began {mins:.0f} min after the symptom ({onset:%H:%M}); cannot be the root cause")
            status = HS.REJECTED
        else:
            checks["timeline"] = "pass"

        # 2. Was the cause still active when users were affected?
        if h.trigger_end and onset and h.trigger_end < onset:
            checks["persistence"] = "fail"
            reasons.append(f"transient: recovered at {h.trigger_end:%H:%M}, before symptoms began")
            status = HS.REJECTED
        else:
            checks["persistence"] = "pass" if h.trigger_time else "unknown"

        # 3. Do we see the signals this cause would necessarily produce?
        exp, why, reqs = _expected(h, idx)
        checks["expected_signals"] = exp
        if exp == "fail":
            reasons.append(why)
            status = HS.REJECTED
        elif exp == "unknown" and status == HS.SUPPORTED:
            reasons.append(why)
            status = HS.INCONCLUSIVE
            requests.extend(reqs)

        # 4. Category-specific falsification
        if h.category == C.BAD_DEPLOYMENT:  # run even if already rejected, so every failed check is reported
            dep_ts = h.trigger_time
            earlier = [a for a in sustained if dep_ts and a.timestamp < dep_ts - TOL]
            if earlier:
                e0 = min(earlier, key=lambda e: e.timestamp)
                mins = (dep_ts - e0.timestamp).total_seconds() / 60
                checks["degradation_before_deploy"] = "fail"
                reasons.append(f"degradation began {mins:.0f} min before the deployment completed ({e0.service} {e0.signal} at {e0.timestamp:%H:%M})")
                h.contradicting_evidence = list(dict.fromkeys(h.contradicting_evidence + [e0.id]))
                status = HS.REJECTED
            else:
                checks["degradation_before_deploy"] = "pass"
                after = sorted([a for a in sustained if dep_ts and a.timestamp >= dep_ts - TOL], key=lambda e: e.timestamp)
                exc = [l for l in idx.logs("exception", h.component) if l.id in h.supporting_evidence]
                if after and after[0].service != h.component and not exc:
                    checks["first_mover"] = "fail"
                    reasons.append(f"first component to degrade was {after[0].service} ({after[0].timestamp:%H:%M}), not the deployed {h.component}; "
                                   f"no new exceptions from the release")
                    h.contradicting_evidence = list(dict.fromkeys(h.contradicting_evidence + [after[0].id]))
                    status = HS.REJECTED
                else:
                    checks["first_mover"] = "pass"
        if h.category == C.THIRD_PARTY_DEGRADATION and idx.logs("429"):
            n = idx.normal(h.component, "dependency.latency_p95_ms")
            if n:
                reasons.append("errors are HTTP 429 with normal latency: rate limiting, not vendor degradation")
                status = HS.REJECTED
        if h.category == C.TRAFFIC_SPIKE and h.component != "web-gateway":
            gw = idx.normal("web-gateway", "http.rps")
            if gw:
                checks["edge_traffic"] = "fail"
                reasons.append("edge traffic at web-gateway is flat, so this is internal amplification, not user traffic")
                status = HS.REJECTED
        if h.category == C.CACHE_STAMPEDE and idx.anomaly("redis-cache", "redis.latency_p99_ms"):
            reasons.append("Redis itself is slow, which explains the misses better than synchronized expiry")
            checks["competing_explanation"] = "fail"
            if status == HS.SUPPORTED:
                status = HS.INCONCLUSIVE
            conf -= 0.25

        h.status = status
        h.critic_notes = reasons
        verdicts.append(CriticVerdict(hypothesis_id=h.id, verdict=status, reasons=reasons or ["consistent with timeline and expected signals"],
                                      checks=checks, confidence_after=max(0.01, min(conf, 0.97))))
        h.confidence = max(0.01, min(conf, 0.97))

    # 5. Upstream explanation: is a surviving hypothesis just a downstream symptom of an earlier one?
    alive = sorted([h for h in hs if h.status in (HS.SUPPORTED, HS.INCONCLUSIVE)],
                   key=lambda h: (h.trigger_time or datetime.max.replace(tzinfo=onset.tzinfo if onset else None), -h.confidence))
    for i, b in enumerate(alive):
        for a in alive[:i]:
            if a.status == HS.SYMPTOM or a.id == b.id:
                continue
            same_vehicle = (b.category == C.BAD_DEPLOYMENT and a.category in MECHANISM_SPECIFIC
                            and set(a.supporting_evidence) & set(b.supporting_evidence + _deploy_code(idx, b)))
            if b.category in CAN_CAUSE.get(a.category, set()) or same_vehicle:
                b.status = HS.SYMPTOM
                b.explained_by = a.id
                note = (f"deployment was the vehicle; the mechanism is {HUMAN_LABEL[a.category].lower()} ({a.id})" if same_vehicle
                        else f"explained as a downstream effect of {a.id} ({HUMAN_LABEL[a.category]}, began {a.trigger_time:%H:%M})")
                b.critic_notes.append(note)
                v = next(v for v in verdicts if v.hypothesis_id == b.id)
                v.verdict, v.reasons = HS.SYMPTOM, v.reasons + [note]
                v.checks["upstream_cause"] = "fail"
                break
        # a mechanism hypothesis can also absorb a *later* generic deploy hypothesis that shares its code change
    for b in [h for h in hs if h.category == C.BAD_DEPLOYMENT and h.status in (HS.SUPPORTED, HS.INCONCLUSIVE)]:
        for a in hs:
            if a.category in MECHANISM_SPECIFIC and a.status == HS.SUPPORTED and set(a.supporting_evidence) & set(_deploy_code(idx, b)):
                b.status, b.explained_by = HS.SYMPTOM, a.id
                b.critic_notes.append(f"deployment was the vehicle; the mechanism is {HUMAN_LABEL[a.category].lower()} ({a.id})")

    # 6. Calibrate confidence from what was actually verified
    supported = [h for h in hs if h.status == HS.SUPPORTED]
    for h in hs:
        v = next(v for v in verdicts if v.hypothesis_id == h.id)
        sources = {idx.by_id[e].source for e in h.supporting_evidence if e in idx.by_id}
        passed = sum(1 for c in v.checks.values() if c == "pass")
        failed = sum(1 for c in v.checks.values() if c == "fail")
        if h.status == HS.SUPPORTED:
            c = 0.3 + 0.35 * h.confidence + 0.06 * min(len(sources), 3) + 0.05 * passed
        elif h.status == HS.INCONCLUSIVE:
            c = 0.15 + 0.3 * h.confidence
        else:
            c = max(0.02, 0.1 * h.confidence - 0.02 * failed)
        h.confidence = round(max(0.01, min(c, 0.97)), 3)
        v.confidence_after = h.confidence
    if len(supported) > 1:
        top = sorted(supported, key=lambda h: -h.confidence)
        margin = top[0].confidence - top[1].confidence
        top[0].confidence = round(max(0.05, top[0].confidence - max(0, 0.15 - margin)), 3)

    # dedupe requests and stop asking once out of rounds
    uniq = {(r.tool, tuple(sorted(r.args.items()))): r for r in requests}
    requests = list(uniq.values()) if round_no < max_rounds else []
    ranked = sorted([h for h in hs if h.status in (HS.SUPPORTED, HS.INCONCLUSIVE)], key=lambda h: -h.confidence)
    questions = []
    if len(ranked) >= 2:
        a, b = ranked[0], ranked[1]
        questions.append(f"What distinguishes {HUMAN_LABEL[a.category]} on {a.component} from {HUMAN_LABEL[b.category]} on {b.component}? "
                         f"Compare onset times ({_hm(a.trigger_time)} vs {_hm(b.trigger_time)}) and whether one can cause the other.")
    n_rej = sum(1 for h in hs if h.status == HS.REJECTED)
    n_sym = sum(1 for h in hs if h.status == HS.SYMPTOM)
    report = CriticReport(round=round_no, verdicts=verdicts, distinguishing_questions=questions, evidence_requests=requests,
                          summary=f"Round {round_no}: {len(supported)} supported, {n_sym} re-classified as symptoms, {n_rej} rejected, "
                                  f"{len(requests)} evidence request(s).")
    return hs, report


def _deploy_code(idx: EvidenceIndex, h: Hypothesis) -> list[str]:
    dep = next((idx.by_id[e] for e in h.supporting_evidence if e in idx.by_id and idx.by_id[e].type == ET.DEPLOYMENT), None)
    if not dep:
        return []
    return [c.id for c in idx.find(type=ET.CODE_CHANGE) if c.metadata.get("deploy_id") == dep.metadata.get("deploy_id")]


def _hm(t: datetime | None) -> str:
    return t.strftime("%H:%M") if t else "?"


# ----------------------------------------------------------------------------- root cause assembly

def build_root_cause(hs: list[Hypothesis], evidence: Iterable[Evidence], symptom: dict | None, use_critic: bool,
                     playbook: dict, preferred: str | None = None) -> RootCause:
    idx = EvidenceIndex(evidence)
    onset = symptom_onset(symptom)
    if use_critic:
        ranked = sorted(hs, key=lambda h: ({HS.SUPPORTED: 0, HS.INCONCLUSIVE: 1, HS.SYMPTOM: 2, HS.CANDIDATE: 2, HS.REJECTED: 3}[h.status], -h.confidence))
        top = ranked[0] if ranked and ranked[0].status in (HS.SUPPORTED, HS.INCONCLUSIVE) and ranked[0].confidence >= 0.3 else None
    else:
        ranked = rank_naive(hs, onset)
        top = ranked[0] if ranked else None
    if preferred == "none":
        top = None
    elif preferred:
        chosen = next((h for h in hs if h.id == preferred and h.status != HS.REJECTED), None)
        if chosen:
            top = chosen
            ranked = [chosen] + [h for h in ranked if h.id != chosen.id]

    if symptom is None or top is None:
        return RootCause(category=C.NO_FAULT_FOUND, root_cause="No user-facing degradation is supported by the evidence; no root cause asserted.",
                         confidence=0.7 if symptom is None else 0.3, affected_service="none", symptom_onset=onset, causal_chain=[],
                         supporting_evidence=[e.id for e in idx.find(type=ET.METRIC_NORMAL)][:6],
                         rejected_alternatives=[RejectedAlternative(hypothesis_id=h.id, category=h.category, component=h.component,
                                                                    reason="; ".join(h.critic_notes) or "no supporting symptom") for h in ranked[:5]],
                         recommended_mitigation="No production change recommended. Review the alert's sensitivity and probe health.",
                         recommended_permanent_fix="Tune alert thresholds / multi-location probe quorum to avoid paging on a single flaky probe.",
                         ranked_hypotheses=[h.id for h in ranked])

    confidence = top.confidence if use_critic else round(min(0.95, naive_score(top, onset) + 0.25), 3)
    # causal chain: timestamped evidence from the root and from everything it explains
    explained = _explained_closure(top, hs)
    chain_ev: list[Evidence] = []
    for h in [top, *explained]:
        chain_ev.extend(idx.by_id[e] for e in h.supporting_evidence if e in idx.by_id)
    chain_ev.extend(idx.by_id[e] for e in (symptom or {}).get("evidence_ids", []) if e in idx.by_id)
    seen, chain = set(), []
    start = (top.trigger_time or onset) - timedelta(minutes=45)
    for e in sorted(chain_ev, key=lambda e: e.timestamp):
        key = (e.service, e.signal)
        # skip negative evidence, and point-in-time state notes stamped at query time (they are not causal events)
        if key in seen or e.type in (ET.METRIC_NORMAL, ET.TOOL_ERROR) or e.timestamp < start or (onset and e.timestamp > onset + timedelta(minutes=10)):
            continue
        seen.add(key)
        chain.append(CausalLink(timestamp=e.timestamp, component=e.service, description=e.content, evidence_ids=[e.id]))
    chain = chain[:8]
    rejected = [RejectedAlternative(hypothesis_id=h.id, category=h.category, component=h.component,
                                    reason="; ".join(h.critic_notes) if h.critic_notes else
                                    f"lower evidence score ({naive_score(h, onset):.2f} vs {naive_score(top, onset):.2f})")
                for h in ranked if h.id != top.id and h.status != HS.SYMPTOM][:6]
    pb = playbook.get(top.category, {})
    return RootCause(category=top.category, root_cause=f"{HUMAN_LABEL[top.category]} on {top.component}: {top.statement}",
                     confidence=confidence, affected_service=top.component, symptom_onset=onset, causal_chain=chain,
                     supporting_evidence=top.supporting_evidence, rejected_alternatives=rejected,
                     symptoms=[f"{HUMAN_LABEL[h.category]} on {h.component}" for h in explained],
                     recommended_mitigation=pb.get("mitigation", "Mitigate impact and continue investigation.").format(c=top.component),
                     recommended_permanent_fix=pb.get("fix", "Address the underlying defect.").format(c=top.component),
                     ranked_hypotheses=[h.id for h in ranked])


def _explained_closure(root: Hypothesis, hs: list[Hypothesis]) -> list[Hypothesis]:
    out, frontier = [], {root.id}
    changed = True
    while changed:
        changed = False
        for h in hs:
            if h.explained_by in frontier and h.id not in frontier:
                frontier.add(h.id)
                out.append(h)
                changed = True
    return sorted(out, key=lambda h: h.trigger_time or datetime.max.replace(tzinfo=root.trigger_time.tzinfo if root.trigger_time else None))

