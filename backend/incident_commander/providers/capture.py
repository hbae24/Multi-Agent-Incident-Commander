"""Read-only, time-bounded telemetry captured from a user-owned checkout sandbox.

The first live-data adapter intentionally supports the existing checkout-service / orders-db
naming convention. It neither invents baseline data nor connects to arbitrary network URLs.
"""
from __future__ import annotations

import math
from datetime import timedelta, timezone

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ..tools.runtime import ToolError
from .base import InfraEvent, LogRecord, MetricSeries, Providers, Topology, Trace
from .synthetic import SyntheticTelemetryProvider

CAPTURE_TOPOLOGY = Topology(services={
    "checkout-service": {"kind": "service", "depends_on": ["orders-db"], "owner": "sandbox"},
    "orders-db": {"kind": "database", "depends_on": [], "engine": "postgres", "owner": "sandbox"},
})


class TelemetryCapture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_start: AwareDatetime
    reported_at: AwareDatetime
    metrics: list[MetricSeries] = Field(min_length=1, max_length=30)
    logs: list[LogRecord] = Field(max_length=5000)
    traces: list[Trace] | None = Field(default=None, max_length=2000)
    infra_events: list[InfraEvent] | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_capture(self):
        if not timedelta(0) < self.reported_at - self.window_start <= timedelta(days=1):
            raise ValueError("capture window must be positive and no longer than 24 hours")
        self.window_start = self.window_start.astimezone(timezone.utc)
        self.reported_at = self.reported_at.astimezone(timezone.utc)
        services = CAPTURE_TOPOLOGY.services
        seen = set()

        def check(service, ts):
            if service not in services:
                raise ValueError(f"unsupported sandbox service: {service}")
            if ts.tzinfo is None or ts.utcoffset() is None or not self.window_start <= ts <= self.reported_at:
                raise ValueError("every timestamp must be timezone-aware and within the capture window")

        for series in self.metrics:
            key = (series.service, series.name)
            if key in seen:
                raise ValueError("duplicate metric series")
            seen.add(key)
            if not 18 <= len(series.points) <= 2000:
                raise ValueError("each metric requires 18–2000 ordered samples (15 baseline, 3 observation)")
            previous = None
            for p in series.points:
                check(series.service, p.ts)
                if previous is not None and p.ts <= previous:
                    raise ValueError("metric timestamps must be strictly increasing")
                if not math.isfinite(p.value):
                    raise ValueError("metric values must be finite")
                if series.name in ("db.available", "http.error_rate") and not 0 <= p.value <= 1:
                    raise ValueError("availability and error rate must be ratios between zero and one")
                p.ts = p.ts.astimezone(timezone.utc)
                previous = p.ts
        if ("checkout-service", "http.error_rate") not in seen:
            raise ValueError("checkout-service http.error_rate is required")
        if ("orders-db", "db.available") not in seen:
            raise ValueError("orders-db db.available is required")
        for log in self.logs:
            check(log.service, log.ts)
            log.ts = log.ts.astimezone(timezone.utc)
        for trace in self.traces or []:
            check(trace.service, trace.start)
            trace.start = trace.start.astimezone(timezone.utc)
            if not math.isfinite(trace.duration_ms) or trace.duration_ms < 0:
                raise ValueError("trace durations must be finite and nonnegative")
            for span in trace.spans:
                check(span.service, span.start)
                span.start = span.start.astimezone(timezone.utc)
                if not math.isfinite(span.duration_ms) or span.duration_ms < 0:
                    raise ValueError("span durations must be finite and nonnegative")
        for event in self.infra_events or []:
            check(event.component, event.ts)
            event.ts = event.ts.astimezone(timezone.utc)
        return self


class CapturedTelemetryProvider(SyntheticTelemetryProvider):
    """Reuse the raw-record query/filter implementation, not synthetic scenario generation."""

    def topology(self):
        return CAPTURE_TOPOLOGY

    def get_traces(self, *args, **kwargs):
        if self.s.traces is None:
            raise ToolError("traces were not collected in this capture")
        return super().get_traces(*args, **kwargs)

    def get_trace(self, *args, **kwargs):
        if self.s.traces is None:
            raise ToolError("traces were not collected in this capture")
        return super().get_trace(*args, **kwargs)


class UncollectedProvider:
    """Missing data is an explicit tool error, never invented healthy/empty evidence."""

    def __getattr__(self, name):
        def unavailable(*args, **kwargs):
            raise ToolError(f"{name} was not collected in this capture")
        return unavailable


class CapturedDatabaseProvider(UncollectedProvider):
    def __init__(self, telemetry):
        self.telemetry = telemetry

    def health(self, database, start, end):
        return {"database": database, "max_connections": None, "client_snapshots": [],
                "series": {n: self.telemetry.query_metric(database, n, start, end)
                           for _, n in self.telemetry.list_metrics(database)}}


class CapturedInfraProvider(UncollectedProvider):
    def __init__(self, capture):
        self.capture = capture

    def infra_events(self, start, end, component=None):
        if self.capture.infra_events is None:
            raise ToolError("infrastructure events were not collected in this capture")
        return [e for e in self.capture.infra_events if start <= e.ts <= min(end, self.capture.reported_at)
                and (component is None or e.component == component)]


def captured_providers(capture: TelemetryCapture) -> Providers:
    tel = CapturedTelemetryProvider(capture)
    return Providers(telemetry=tel, git=UncollectedProvider(), database=CapturedDatabaseProvider(tel),
                     cache=UncollectedProvider(), infrastructure=CapturedInfraProvider(capture))
