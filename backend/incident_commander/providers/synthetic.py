"""Synthetic implementations of the provider interfaces, backed by a Scenario.

Providers return *raw* data, exactly as a real backend would. They never expose ground truth.
"Now" is the incident's reported time: data after that does not exist yet.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..scenarios.builder import TOPOLOGY, Scenario
from .base import (Commit, ContainerEvent, Deployment, EnvChange, InfraEvent, LogRecord, MetricSeries, Providers,
                   SlowQuery, Topology, Trace)


class _Base:
    def __init__(self, scenario: Scenario):
        self.s = scenario

    def _clamp(self, end: datetime) -> datetime:
        return min(end, self.s.reported_at)


class SyntheticTelemetryProvider(_Base):
    def topology(self) -> Topology:
        return TOPOLOGY

    def list_metrics(self, service: str | None = None) -> list[tuple[str, str]]:
        return [(m.service, m.name) for m in self.s.metrics if service is None or m.service == service]

    def query_metric(self, service: str, name: str, start: datetime, end: datetime) -> MetricSeries | None:
        end = self._clamp(end)
        for m in self.s.metrics:
            if m.service == service and m.name == name:
                return MetricSeries(service=service, name=name, unit=m.unit,
                                    points=[p for p in m.points if start <= p.ts <= end])
        return None

    def search_logs(self, start, end, service=None, level=None, query=None, limit=200):
        end = self._clamp(end)
        rx = re.compile(re.escape(query), re.I) if query else None
        levels = None
        if level:
            order = ["DEBUG", "INFO", "WARN", "ERROR"]
            levels = set(order[order.index(level.upper()):]) if level.upper() in order else {level.upper()}
        hits = [l for l in self.s.logs if start <= l.ts <= end and (service is None or l.service == service)
                and (levels is None or l.level in levels) and (rx is None or rx.search(l.message))]
        return hits[:limit], len(hits)

    def get_traces(self, service, start, end, endpoint=None, min_duration_ms=0, limit=20):
        end = self._clamp(end)
        out = [tr for tr in self.s.traces if tr.service == service and start <= tr.start <= end
               and (endpoint is None or tr.endpoint == endpoint) and tr.duration_ms >= min_duration_ms]
        out.sort(key=lambda tr: tr.duration_ms, reverse=True)
        return out[:limit]

    def get_trace(self, trace_id: str) -> Trace | None:
        return next((tr for tr in self.s.traces if tr.trace_id == trace_id), None)


class SyntheticGitProvider(_Base):
    def list_deployments(self, start, end, service=None) -> list[Deployment]:
        end = self._clamp(end)
        return [d for d in self.s.deployments if start <= d.completed_at <= end and (service is None or d.service == service)]

    def list_commits(self, start, end, service=None) -> list[Commit]:
        end = self._clamp(end)
        return [c for c in self.s.commits if start <= c.ts <= end and (service is None or c.service == service)]

    def get_commit(self, sha: str) -> Commit | None:
        return next((c for c in self.s.commits if c.sha.startswith(sha)), None)

    def search_code(self, query: str) -> list[dict[str, str]]:
        rx = re.compile(re.escape(query), re.I)
        out = []
        for c in self.s.commits:
            for f in c.files:
                if rx.search(f.diff) or rx.search(f.path):
                    out.append({"sha": c.sha, "path": f.path, "snippet": f.diff[:300]})
        return out


class SyntheticDatabaseProvider(_Base):
    def __init__(self, scenario: Scenario, telemetry: SyntheticTelemetryProvider):
        super().__init__(scenario)
        self.tel = telemetry

    def health(self, database: str, start, end) -> dict[str, Any]:
        names = [n for (svc, n) in self.tel.list_metrics(database)]
        series = {n: self.tel.query_metric(database, n, start, end) for n in names}
        snaps = [c for c in self.s.db_clients.get(database, [])
                 if (self.s.window_start.timestamp() + c["minute"] * 60) <= self._clamp(end).timestamp()]
        return {"database": database, "series": series, "max_connections": 200 if database == "orders-db" else 100,
                "client_snapshots": snaps}

    def slow_queries(self, database, start, end) -> list[SlowQuery]:
        end = self._clamp(end)
        return [q for q in self.s.slow_queries if q.database == database and start <= q.ts <= end]


class SyntheticCacheProvider(_Base):
    def __init__(self, scenario: Scenario, telemetry: SyntheticTelemetryProvider):
        super().__init__(scenario)
        self.tel = telemetry

    def health(self, cache: str, start, end) -> dict[str, Any]:
        names = [n for (svc, n) in self.tel.list_metrics(cache)]
        return {"cache": cache, "series": {n: self.tel.query_metric(cache, n, start, end) for n in names},
                "notes": list(self.s.cache_notes)}


class SyntheticInfrastructureProvider(_Base):
    def __init__(self, scenario: Scenario, telemetry: SyntheticTelemetryProvider):
        super().__init__(scenario)
        self.tel = telemetry

    def container_events(self, service, start, end) -> list[ContainerEvent]:
        end = self._clamp(end)
        return [e for e in self.s.container_events if e.service == service and start <= e.ts <= end]

    def env_history(self, service, start, end) -> tuple[dict[str, str], list[EnvChange]]:
        end = self._clamp(end)
        changes = [c for c in self.s.env_changes if c.service == service and start <= c.ts <= end]
        return dict(self.s.env_current.get(service, {})), changes

    def dependency_status(self, name, start, end) -> dict[str, Any]:
        names = [n for (svc, n) in self.tel.list_metrics(name)]
        posted = [dict(p) for p in self.s.vendor_status.get(name, [])
                  if self.s.window_start.timestamp() + p["posted_minute"] * 60 <= self._clamp(end).timestamp()]
        return {"dependency": name, "kind": TOPOLOGY.services.get(name, {}).get("kind", "unknown"),
                "series": {n: self.tel.query_metric(name, n, start, end) for n in names}, "status_page": posted}

    def infra_events(self, start, end, component=None) -> list[InfraEvent]:
        end = self._clamp(end)
        return [e for e in self.s.infra_events if start <= e.ts <= end and (component is None or e.component == component)]


def synthetic_providers(scenario: Scenario) -> Providers:
    tel = SyntheticTelemetryProvider(scenario)
    return Providers(telemetry=tel, git=SyntheticGitProvider(scenario), database=SyntheticDatabaseProvider(scenario, tel),
                     cache=SyntheticCacheProvider(scenario, tel), infrastructure=SyntheticInfrastructureProvider(scenario, tel))
