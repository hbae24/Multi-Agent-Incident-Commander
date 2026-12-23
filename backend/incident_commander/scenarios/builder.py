"""A small DSL for building deterministic synthetic incidents.

Every scenario shares one realistic e-commerce topology and a healthy baseline (metrics with
noise, routine logs, normal traces). A scenario then layers *effects* on top: the fault itself,
its downstream symptoms and deliberate distractors. A fixed RNG seed makes each scenario
byte-for-byte repeatable, which is what lets it serve as a benchmark.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from pydantic import BaseModel

from ..domain.taxonomy import RootCauseCategory
from ..providers.base import (Commit, ContainerEvent, Deployment, EnvChange, FileChange, InfraEvent,
                              LogRecord, MetricPoint, MetricSeries, SlowQuery, Span, Topology, Trace)

BASE_TIME = datetime(2026, 11, 18, 13, 0, tzinfo=timezone.utc)
N_MINUTES = 120

TOPOLOGY = Topology(services={
    "web-gateway": {"kind": "service", "depends_on": ["checkout-service", "catalog-service", "search-service"], "owner": "edge"},
    "checkout-service": {"kind": "service", "depends_on": ["payments-service", "inventory-service", "orders-db", "redis-cache", "shipping-api", "order-events"], "owner": "checkout"},
    "payments-service": {"kind": "service", "depends_on": ["stripe-api", "coredns"], "owner": "payments"},
    "inventory-service": {"kind": "service", "depends_on": ["orders-db"], "owner": "fulfilment"},
    "catalog-service": {"kind": "service", "depends_on": ["redis-cache", "orders-db"], "owner": "catalog"},
    "search-service": {"kind": "service", "depends_on": ["orders-db-replica"], "owner": "search"},
    "order-worker": {"kind": "worker", "depends_on": ["order-events", "orders-db", "email-api"], "owner": "fulfilment"},
    "analytics-worker": {"kind": "worker", "depends_on": ["orders-db"], "owner": "data"},
    "orders-db": {"kind": "database", "engine": "postgres", "depends_on": [], "owner": "platform"},
    "orders-db-replica": {"kind": "database", "engine": "postgres", "replica_of": "orders-db", "depends_on": ["orders-db"], "owner": "platform"},
    "redis-cache": {"kind": "cache", "engine": "redis", "depends_on": [], "owner": "platform"},
    "order-events": {"kind": "queue", "engine": "sqs", "depends_on": [], "owner": "platform"},
    "stripe-api": {"kind": "third_party", "depends_on": [], "owner": "vendor"},
    "shipping-api": {"kind": "third_party", "depends_on": [], "owner": "vendor"},
    "email-api": {"kind": "third_party", "depends_on": [], "owner": "vendor"},
    "coredns": {"kind": "infrastructure", "depends_on": [], "owner": "platform"},
})

HTTP_SERVICES = {"web-gateway": (180, 900), "checkout-service": (240, 420), "payments-service": (160, 260),
                 "inventory-service": (45, 380), "catalog-service": (35, 1500), "search-service": (90, 300)}
WORKERS = {"order-worker": 300, "analytics-worker": 20}
THIRD_PARTY = {"stripe-api": 210, "shipping-api": 140, "email-api": 95}


class GroundTruth(BaseModel):
    category: RootCauseCategory
    affected_services: list[str]
    also_accept: list[RootCauseCategory] = []
    key_signals: list[str]  # "service:signal" pairs a correct diagnosis should cite
    explanation: str
    distractors: list[str] = []


class Scenario(BaseModel):
    id: str
    title: str
    prompt: str
    entry_service: str
    severity: str = "sev2"
    difficulty: str = "medium"
    reported_at: datetime
    window_start: datetime
    metrics: list[MetricSeries]
    logs: list[LogRecord]
    traces: list[Trace]
    deployments: list[Deployment]
    commits: list[Commit]
    env_current: dict[str, dict[str, str]]
    env_changes: list[EnvChange]
    container_events: list[ContainerEvent]
    slow_queries: list[SlowQuery]
    infra_events: list[InfraEvent]
    db_clients: dict[str, list[dict[str, Any]]]
    cache_notes: list[str]
    vendor_status: dict[str, list[dict[str, Any]]]
    tool_faults: dict[str, dict[str, Any]] = {}
    ground_truth: GroundTruth

    def public_summary(self) -> dict[str, Any]:
        """What the UI may show before an investigation: no ground truth."""
        return {"id": self.id, "title": self.title, "prompt": self.prompt, "entry_service": self.entry_service,
                "severity": self.severity, "difficulty": self.difficulty, "reported_at": self.reported_at.isoformat()}


def t(minute: float) -> datetime:
    return BASE_TIME + timedelta(minutes=minute)


# ------------------------------------------------------------------------------ effects

Effect = Callable[[int, float, float], float]  # (minute, current_value, baseline) -> new value


def step(at: float, value: float | None = None, factor: float | None = None, until: float | None = None) -> Effect:
    def f(i: int, v: float, base: float) -> float:
        if i >= at and (until is None or i < until):
            return value if value is not None else v * (factor or 1)
        return v
    return f


def ramp(at: float, until: float, to: float, hold: bool = True, end: float | None = None) -> Effect:
    """Linear ramp from current value to ``to`` between ``at`` and ``until``; optionally ends at ``end``."""
    def f(i: int, v: float, base: float) -> float:
        if i < at or (end is not None and i >= end):
            return v
        if i >= until:
            return to if hold else v
        frac = (i - at) / max(until - at, 1e-9)
        return v + (to - v) * frac
    return f


class ScenarioBuilder:
    def __init__(self, sid: str, title: str, prompt: str, entry_service: str, reported_min: int = 110,
                 seed: int = 7, severity: str = "sev2", difficulty: str = "medium"):
        self.sid, self.title, self.prompt, self.entry = sid, title, prompt, entry_service
        self.reported_min, self.severity, self.difficulty = reported_min, severity, difficulty
        self.rng = random.Random(seed)
        self._effects: dict[tuple[str, str], list[Effect]] = {}
        self._metric_defs: dict[tuple[str, str], tuple[str, float, float, float, float]] = {}
        self.logs: list[LogRecord] = []
        self.traces: list[Trace] = []
        self.deployments: list[Deployment] = []
        self.commits: list[Commit] = []
        self.env_current: dict[str, dict[str, str]] = {}
        self.env_changes: list[EnvChange] = []
        self.container_events: list[ContainerEvent] = []
        self.slow_queries: list[SlowQuery] = []
        self.infra_events: list[InfraEvent] = []
        self.db_clients: dict[str, list[dict[str, Any]]] = {}
        self.cache_notes: list[str] = []
        self.vendor_status: dict[str, list[dict[str, Any]]] = {}
        self.tool_faults: dict[str, dict[str, Any]] = {}
        self._trace_effects: list[tuple[str, str, float, float | None, float, str | None]] = []
        self._extra_spans: list[tuple[str, float, float | None, tuple[str, str, float, str]]] = []
        self._client_effects: list[tuple[str, float, float | None, str, int]] = []
        self._baseline()

    # -------------------------------------------------------------------- baseline
    def _metric(self, service: str, name: str, unit: str, base: float, noise: float = 0.04,
                lo: float = 0.0, hi: float = float("inf")) -> None:
        self._metric_defs[(service, name)] = (unit, base, noise, lo, hi)

    def _baseline(self) -> None:
        for svc, (lat, rps) in HTTP_SERVICES.items():
            self._metric(svc, "http.latency_p95_ms", "ms", lat)
            self._metric(svc, "http.error_rate", "ratio", 0.002, noise=0.25, hi=1)
            self._metric(svc, "http.rps", "req/s", rps)
            self._metric(svc, "container.cpu_pct", "%", 34, noise=0.06, hi=100)
            self._metric(svc, "container.memory_mb", "MB", 820, noise=0.01)
        for svc, thr in WORKERS.items():
            self._metric(svc, "worker.throughput_per_min", "jobs/min", thr)
            self._metric(svc, "container.cpu_pct", "%", 28, noise=0.06, hi=100)
            self._metric(svc, "container.memory_mb", "MB", 610, noise=0.01)
        self._metric("orders-db", "db.pool_utilization", "ratio", 0.38, noise=0.05, hi=1)
        self._metric("orders-db", "db.active_connections", "count", 76, noise=0.05)
        self._metric("orders-db", "db.query_latency_p95_ms", "ms", 12)
        self._metric("orders-db", "db.deadlocks_per_min", "count", 0, noise=0)
        self._metric("orders-db", "db.cpu_pct", "%", 31, noise=0.05, hi=100)
        self._metric("orders-db-replica", "db.replica_lag_s", "s", 0.4, noise=0.2)
        self._metric("orders-db-replica", "db.query_latency_p95_ms", "ms", 9)
        self._metric("redis-cache", "redis.latency_p99_ms", "ms", 1.8, noise=0.06)
        self._metric("redis-cache", "cache.hit_rate", "ratio", 0.91, noise=0.008, hi=1)
        self._metric("redis-cache", "redis.evictions_per_min", "count", 12, noise=0.2)
        self._metric("redis-cache", "redis.memory_pct", "%", 61, noise=0.01, hi=100)
        self._metric("order-events", "queue.depth", "messages", 40, noise=0.2)
        self._metric("order-events", "queue.consumer_count", "count", 6, noise=0)
        for dep, lat in THIRD_PARTY.items():
            self._metric(dep, "dependency.latency_p95_ms", "ms", lat)
            self._metric(dep, "dependency.error_rate", "ratio", 0.001, noise=0.3, hi=1)
            self._metric(dep, "dependency.request_rate", "req/s", 60 if dep != "email-api" else 8)
        self._metric("coredns", "dns.error_rate", "ratio", 0.0005, noise=0.3, hi=1)
        self._metric("coredns", "dns.latency_ms", "ms", 2.1)

        for svc in HTTP_SERVICES:
            self.env_current[svc] = {"LOG_LEVEL": "info", "DB_POOL_SIZE": "40", "HTTP_TIMEOUT_MS": "3000"}
        self.env_current["payments-service"].update({"PAYMENTS_PROVIDER_TIMEOUT_MS": "5000", "STRIPE_API_BASE": "https://api.stripe.com"})
        self.env_current["checkout-service"].update({"CACHE_TTL_SECONDS": "300", "RETRY_MAX_ATTEMPTS": "3"})
        self.db_clients["orders-db"] = [{"minute": 0, "clients": {"checkout-service": 40, "inventory-service": 18, "catalog-service": 9, "order-worker": 7, "analytics-worker": 2}}]

        # routine noise logs: realistic chatter that an investigator must filter out
        info_templates = ["request completed path=/api/{p} status=200 duration_ms={d}", "health check ok",
                          "cache refresh complete keys={k}", "processed batch size={k}", "feature flags reloaded version={v}"]
        warn_templates = ["slow request path=/api/{p} duration_ms={d2}", "deprecated header X-Client-Version used by client",
                          "retrying idempotent request attempt=2", "GC pause {g}ms", "connection reset by peer, reconnecting"]
        paths = ["cart", "checkout", "products", "orders/history", "search", "payments/intent"]
        for minute in range(0, N_MINUTES, 2):
            for svc in list(HTTP_SERVICES) + list(WORKERS):
                if self.rng.random() < 0.55:
                    tpl = self.rng.choice(info_templates)
                    self._log(minute + self.rng.random() * 2, svc, "INFO", tpl.format(
                        p=self.rng.choice(paths), d=self.rng.randint(20, 300), k=self.rng.randint(10, 900), v=self.rng.randint(100, 140)))
            if self.rng.random() < 0.35:
                svc = self.rng.choice(list(HTTP_SERVICES))
                tpl = self.rng.choice(warn_templates)
                self._log(minute + self.rng.random() * 2, svc, "WARN", tpl.format(
                    p=self.rng.choice(paths), d2=self.rng.randint(1200, 2500), g=self.rng.randint(40, 120)))
        # a background error that is always present and irrelevant
        for minute in range(3, N_MINUTES, 17):
            self._log(minute, "catalog-service", "ERROR", "image thumbnail not found sku=SKU-{}".format(self.rng.randint(1000, 9999)))

        self._trace_profiles = {
            ("checkout-service", "POST /api/checkout"): [("checkout-service", "validate_cart", 18), ("redis-cache", "GET cart:*", 2),
                                                          ("orders-db", "SELECT inventory", 9), ("payments-service", "POST /payments/intent", 140),
                                                          ("stripe-api", "POST /v1/payment_intents", 120), ("orders-db", "INSERT orders", 11),
                                                          ("order-events", "publish order.created", 4)],
            ("checkout-service", "GET /api/orders/history"): [("checkout-service", "auth", 6), ("orders-db", "SELECT orders by customer", 14)],
            ("catalog-service", "GET /api/products"): [("redis-cache", "GET product:*", 2), ("catalog-service", "render", 12)],
            ("search-service", "GET /api/search"): [("orders-db-replica", "SELECT search_index", 30), ("search-service", "rank", 20)],
        }

    # -------------------------------------------------------------------- helpers
    def _log(self, minute: float, service: str, level: str, message: str, **attrs: Any) -> None:
        self.logs.append(LogRecord(ts=t(minute), service=service, level=level, message=message, attrs=attrs))

    def effect(self, service: str, metric: str, *effects: Effect) -> "ScenarioBuilder":
        self._effects.setdefault((service, metric), []).extend(effects)
        return self

    def logs_burst(self, service: str, level: str, template: str, start: float, end: float, per_min: float = 3,
                   **attrs: Any) -> "ScenarioBuilder":
        minute = start
        while minute < end:
            n = max(1, int(per_min)) if per_min >= 1 else (1 if self.rng.random() < per_min else 0)
            for _ in range(n):
                msg = template.format(n=self.rng.randint(100, 999), ms=self.rng.randint(3000, 9000),
                                      id=f"{self.rng.randint(10**5, 10**6 - 1)}")
                self._log(minute + self.rng.random(), service, level, msg, **attrs)
            minute += 1
        return self

    def log(self, minute: float, service: str, level: str, message: str, **attrs: Any) -> "ScenarioBuilder":
        self._log(minute, service, level, message, **attrs)
        return self

    def deploy(self, did: str, service: str, version: str, start: float, end: float, commits: list[Commit],
               author: str = "ci-bot") -> "ScenarioBuilder":
        self.commits.extend(commits)
        self.deployments.append(Deployment(id=did, service=service, version=version, started_at=t(start), completed_at=t(end),
                                           commit_shas=[c.sha for c in commits], author=author))
        self._log(start, service, "INFO", f"deployment {did} started version={version}")
        self._log(end, service, "INFO", f"deployment {did} completed version={version}")
        return self

    def commit(self, sha: str, minute: float, service: str, message: str, files: dict[str, str], author: str = "dev@shop.io") -> Commit:
        return Commit(sha=sha, ts=t(minute), author=author, service=service, message=message,
                      files=[FileChange(path=p, diff=d) for p, d in files.items()])

    def env_change(self, minute: float, service: str, key: str, new: str, actor: str = "config-service") -> "ScenarioBuilder":
        old = self.env_current.setdefault(service, {}).get(key)
        self.env_changes.append(EnvChange(ts=t(minute), service=service, key=key, old=old, new=new, actor=actor))
        self.env_current[service][key] = new
        self._log(minute, service, "INFO", f"runtime config reloaded keys=[{key}]")
        return self

    def container_event(self, minute: float, service: str, reason: str, detail: str = "", pod: str | None = None) -> "ScenarioBuilder":
        self.container_events.append(ContainerEvent(ts=t(minute), service=service, pod=pod or f"{service}-7d9f{self.rng.randint(10, 99)}",
                                                    reason=reason, detail=detail))
        return self

    def slow_query(self, minute: float, query: str, duration_ms: float, calls: int, plan: str = "", database: str = "orders-db") -> "ScenarioBuilder":
        self.slow_queries.append(SlowQuery(ts=t(minute), database=database, query=query, duration_ms=duration_ms, calls=calls, plan=plan))
        return self

    def infra_event(self, minute: float, component: str, kind: str, detail: str) -> "ScenarioBuilder":
        self.infra_events.append(InfraEvent(ts=t(minute), component=component, kind=kind, detail=detail))
        return self

    def db_clients_at(self, minute: float, clients: dict[str, int], database: str = "orders-db") -> "ScenarioBuilder":
        self.db_clients.setdefault(database, []).append({"minute": minute, "clients": clients})
        return self

    def trace_effect(self, endpoint_service: str, endpoint: str, op: str, at: float, duration_ms: float,
                     status: str | None = None, until: float | None = None) -> "ScenarioBuilder":
        self._trace_effects.append((f"{endpoint_service}|{endpoint}", op, at, until, duration_ms, status))
        return self

    def fault(self, tool: str, mode: str, times: int = 1) -> "ScenarioBuilder":
        self.tool_faults[tool] = {"mode": mode, "times": times}
        return self

    # -------------------------------------------------------------------- build
    def _build_metrics(self) -> list[MetricSeries]:
        out = []
        for (svc, name), (unit, base, noise, lo, hi) in self._metric_defs.items():
            pts = []
            for i in range(N_MINUTES):
                v = base
                for eff in self._effects.get((svc, name), []):
                    v = eff(i, v, base)
                v = v * (1 + self.rng.gauss(0, noise)) if noise else v
                v = min(max(v, lo), hi)
                pts.append(MetricPoint(ts=t(i), value=round(v, 4)))
            out.append(MetricSeries(service=svc, name=name, unit=unit, points=pts))
        return out

    def _build_traces(self) -> list[Trace]:
        traces = []
        n = 0
        for (svc, endpoint), profile in self._trace_profiles.items():
            for minute in range(0, self.reported_min, 3):
                n += 1
                start = t(minute + self.rng.random())
                spans, cursor, status = [], 0.0, "ok"
                root_id = f"s{n}-0"
                for k, (ssvc, op, base_ms) in enumerate(profile):
                    dur = base_ms * (1 + abs(self.rng.gauss(0, 0.15)))
                    sstatus = "ok"
                    for key, eop, at, until, dms, est in self._trace_effects:
                        if key == f"{svc}|{endpoint}" and eop == op and minute >= at and (until is None or minute < until):
                            dur = dms * (1 + abs(self.rng.gauss(0, 0.1)))
                            if est:
                                sstatus, status = est, "error"
                    spans.append(Span(span_id=f"s{n}-{k + 1}", parent_id=root_id, service=ssvc, operation=op,
                                      start=start + timedelta(milliseconds=cursor), duration_ms=round(dur, 1), status=sstatus))
                    cursor += dur
                total = cursor + 5
                spans.insert(0, Span(span_id=root_id, parent_id=None, service=svc, operation=endpoint, start=start,
                                     duration_ms=round(total, 1), status=status))
                traces.append(Trace(trace_id=f"tr-{self.sid[:6]}-{n:04d}", endpoint=endpoint, service=svc, start=start,
                                    duration_ms=round(total, 1), status=status, spans=spans))
        return traces

    def build(self, truth: GroundTruth) -> Scenario:
        reported = t(self.reported_min)
        logs = sorted([l for l in self.logs if l.ts <= reported], key=lambda r: r.ts)
        return Scenario(
            id=self.sid, title=self.title, prompt=self.prompt, entry_service=self.entry, severity=self.severity,
            difficulty=self.difficulty, reported_at=reported, window_start=BASE_TIME,
            metrics=self._build_metrics(), logs=logs, traces=self._build_traces(), deployments=self.deployments,
            commits=self.commits, env_current=self.env_current, env_changes=self.env_changes,
            container_events=self.container_events, slow_queries=self.slow_queries, infra_events=self.infra_events,
            db_clients=self.db_clients, cache_notes=self.cache_notes, vendor_status=self.vendor_status,
            tool_faults=self.tool_faults, ground_truth=truth)
