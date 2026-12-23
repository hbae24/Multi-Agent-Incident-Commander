"""Provider interfaces: the seam between agents/tools and the outside world.

Agents never touch a provider directly — tools do. Tools depend only on these Protocols,
so ``SyntheticTelemetryProvider`` can later be swapped for ``DatadogTelemetryProvider``
without touching the graph or the agents.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel


# ----------------------------------------------------------------- raw environment records

class MetricPoint(BaseModel):
    ts: datetime
    value: float


class MetricSeries(BaseModel):
    service: str
    name: str
    unit: str
    points: list[MetricPoint]


class LogRecord(BaseModel):
    ts: datetime
    service: str
    level: str
    message: str
    attrs: dict[str, Any] = {}


class Span(BaseModel):
    span_id: str
    parent_id: str | None
    service: str
    operation: str
    start: datetime
    duration_ms: float
    status: str = "ok"
    attrs: dict[str, Any] = {}


class Trace(BaseModel):
    trace_id: str
    endpoint: str
    service: str
    start: datetime
    duration_ms: float
    status: str
    spans: list[Span]


class Deployment(BaseModel):
    id: str
    service: str
    version: str
    started_at: datetime
    completed_at: datetime
    commit_shas: list[str]
    author: str
    status: str = "succeeded"


class FileChange(BaseModel):
    path: str
    diff: str


class Commit(BaseModel):
    sha: str
    ts: datetime
    author: str
    service: str
    message: str
    files: list[FileChange]


class EnvChange(BaseModel):
    ts: datetime
    service: str
    key: str
    old: str | None
    new: str | None
    actor: str


class ContainerEvent(BaseModel):
    ts: datetime
    service: str
    pod: str
    reason: str  # OOMKilled, CrashLoopBackOff, Error, ScaledDown, ...
    detail: str = ""


class SlowQuery(BaseModel):
    ts: datetime
    database: str
    query: str
    duration_ms: float
    calls: int
    plan: str = ""


class InfraEvent(BaseModel):
    ts: datetime
    component: str
    kind: str
    detail: str


class Topology(BaseModel):
    services: dict[str, dict[str, Any]]  # name -> {kind, depends_on: [...], owner}


# ----------------------------------------------------------------- provider protocols

class TelemetryProvider(Protocol):
    def topology(self) -> Topology: ...
    def list_metrics(self, service: str | None = None) -> list[tuple[str, str]]: ...
    def query_metric(self, service: str, name: str, start: datetime, end: datetime) -> MetricSeries | None: ...
    def search_logs(self, start: datetime, end: datetime, service: str | None = None,
                    level: str | None = None, query: str | None = None, limit: int = 200) -> tuple[list[LogRecord], int]: ...
    def get_traces(self, service: str, start: datetime, end: datetime, endpoint: str | None = None,
                   min_duration_ms: float = 0, limit: int = 20) -> list[Trace]: ...
    def get_trace(self, trace_id: str) -> Trace | None: ...


class GitProvider(Protocol):
    def list_deployments(self, start: datetime, end: datetime, service: str | None = None) -> list[Deployment]: ...
    def list_commits(self, start: datetime, end: datetime, service: str | None = None) -> list[Commit]: ...
    def get_commit(self, sha: str) -> Commit | None: ...
    def search_code(self, query: str) -> list[dict[str, str]]: ...


class DatabaseProvider(Protocol):
    def health(self, database: str, start: datetime, end: datetime) -> dict[str, Any]: ...
    def slow_queries(self, database: str, start: datetime, end: datetime) -> list[SlowQuery]: ...


class CacheProvider(Protocol):
    def health(self, cache: str, start: datetime, end: datetime) -> dict[str, Any]: ...


class InfrastructureProvider(Protocol):
    def container_events(self, service: str, start: datetime, end: datetime) -> list[ContainerEvent]: ...
    def env_history(self, service: str, start: datetime, end: datetime) -> tuple[dict[str, str], list[EnvChange]]: ...
    def dependency_status(self, name: str, start: datetime, end: datetime) -> dict[str, Any]: ...
    def infra_events(self, start: datetime, end: datetime, component: str | None = None) -> list[InfraEvent]: ...


class Providers(BaseModel):
    """Bundle handed to the tool layer. Typed as Any so Protocol implementations can be swapped."""
    telemetry: Any
    git: Any
    database: Any
    cache: Any
    infrastructure: Any

    model_config = {"arbitrary_types_allowed": True}
