"""Deterministic signal analysis: anomaly onset, recovery, shape and log clustering.

This is ordinary statistics, so it is code, not an agent. Tools run it on raw data and hand
agents a compact, verifiable summary ("onset 14:03, 1.8ms → 46ms") instead of 120 raw points.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import datetime

from ..providers.base import LogRecord, MetricSeries

# (relative threshold vs baseline, absolute floor, direction) per metric. Direction "up"/"down"/"both".
THRESHOLDS: dict[str, tuple[float, float, str]] = {
    "http.latency_p95_ms": (0.6, 60, "up"),
    "http.error_rate": (0.0, 0.012, "up"),
    "http.rps": (0.6, 50, "both"),
    "container.cpu_pct": (0.0, 22, "up"),
    "container.memory_mb": (0.12, 60, "both"),
    "worker.throughput_per_min": (0.45, 5, "both"),
    "db.available": (0.0, 0.5, "down"),
    "db.pool_utilization": (0.0, 0.2, "up"),
    "db.active_connections": (0.4, 15, "up"),
    "db.query_latency_p95_ms": (1.0, 15, "up"),
    "db.deadlocks_per_min": (0.0, 2, "up"),
    "db.cpu_pct": (0.0, 22, "up"),
    "db.replica_lag_s": (0.0, 10, "up"),
    "redis.latency_p99_ms": (1.5, 2.5, "up"),
    "cache.hit_rate": (0.0, 0.12, "down"),
    "redis.evictions_per_min": (2.0, 30, "up"),
    "redis.memory_pct": (0.0, 15, "up"),
    "queue.depth": (3.0, 400, "up"),
    "queue.consumer_count": (0.4, 1, "down"),
    "dependency.latency_p95_ms": (0.8, 80, "up"),
    "dependency.error_rate": (0.0, 0.015, "up"),
    "dependency.request_rate": (0.8, 15, "both"),
    "dns.error_rate": (0.0, 0.02, "up"),
    "dns.latency_ms": (2.0, 10, "up"),
}

BASELINE_POINTS = 15
SUSTAIN = 3
RECOVER = 5


@dataclass
class Anomaly:
    onset: datetime
    end: datetime | None
    baseline: float
    peak: float
    direction: str
    shape: str          # step | gradual | transient
    ratio: float

    def describe(self, unit: str) -> str:
        def fmt(v: float) -> str:
            if unit == "ratio":
                return f"{v * 100:.1f}%"
            return f"{v:,.1f}{unit if unit in ('ms', 's', '%') else ' ' + unit}"
        verb = "rose" if self.direction == "up" else "fell"
        txt = f"{verb} from {fmt(self.baseline)} to {fmt(self.peak)} starting {self.onset:%H:%M}"
        if self.shape == "gradual":
            txt += " (gradual, sustained growth)"
        if self.end:
            txt += f", recovered by {self.end:%H:%M}"
        return txt


def detect_anomaly(series: MetricSeries) -> Anomaly | None:
    pts = series.points
    if len(pts) < BASELINE_POINTS + SUSTAIN:
        return None
    base_vals = [p.value for p in pts[:BASELINE_POINTS]]
    base = statistics.median(base_vals)
    mad = statistics.median([abs(v - base) for v in base_vals]) * 1.4826
    rel, floor, direction = THRESHOLDS.get(series.name, (0.6, 0.0, "both"))
    thresh = max(4 * mad, rel * abs(base), floor)

    def dev(v: float) -> float:
        d = v - base
        if direction == "up":
            return d
        if direction == "down":
            return -d
        return abs(d)

    onset_idx = None
    for i in range(BASELINE_POINTS, len(pts) - SUSTAIN + 1):
        if all(dev(pts[j].value) > thresh for j in range(i, i + SUSTAIN)):
            onset_idx = i
            break
    if onset_idx is None:
        return None
    # walk back to where the excursion actually began (first point beyond half the threshold)
    k = onset_idx
    while k - 1 >= BASELINE_POINTS and dev(pts[k - 1].value) > thresh * 0.5:
        k -= 1
    onset_idx = k
    end_idx = None
    for i in range(onset_idx + SUSTAIN, len(pts) - RECOVER + 1):
        if all(dev(pts[j].value) <= thresh * 0.5 for j in range(i, i + RECOVER)):
            end_idx = i
            break
    window = pts[onset_idx:end_idx] if end_idx else pts[onset_idx:]
    peak_pt = max(window, key=lambda p: dev(p.value))
    sign = "up" if peak_pt.value >= base else "down"
    peak_idx = pts.index(peak_pt)
    minutes_to_peak = (peak_idx - onset_idx)
    if end_idx is not None and end_idx - onset_idx <= 15:
        shape = "transient"
    elif minutes_to_peak >= 20 and _monotonic_fraction([p.value for p in pts[onset_idx:peak_idx + 1]], sign) > 0.55:
        shape = "gradual"
    else:
        shape = "step"
    ratio = (peak_pt.value / base) if base else float("inf")
    return Anomaly(onset=pts[onset_idx].ts, end=pts[end_idx].ts if end_idx else None, baseline=round(base, 4),
                   peak=round(peak_pt.value, 4), direction=sign, shape=shape, ratio=round(ratio, 2) if base else 999.0)


def _monotonic_fraction(vals: list[float], sign: str) -> float:
    if len(vals) < 3:
        return 0.0
    # compare 5-point means to smooth noise
    chunks = [statistics.mean(vals[i:i + 5]) for i in range(0, len(vals), 5)]
    if len(chunks) < 2:
        return 0.0
    good = sum(1 for a, b in zip(chunks, chunks[1:]) if (b > a if sign == "up" else b < a))
    return good / (len(chunks) - 1)


def downsample(series: MetricSeries, n: int = 40) -> list[list]:
    pts = series.points
    if not pts:
        return []
    stride = max(1, len(pts) // n)
    return [[p.ts.isoformat(), p.value] for p in pts[::stride]]


# ------------------------------------------------------------------------------ log clustering

_NUM = re.compile(r"\b\d+(\.\d+)?\b")
_HEX = re.compile(r"\b[0-9a-f]{6,}\b", re.I)

# classify a message template into a signal family (used for "log:<family>" signal keys)
LOG_FAMILIES: list[tuple[str, re.Pattern]] = [
    ("deadlock", re.compile(r"deadlock", re.I)),
    ("429", re.compile(r"\b429\b|too many requests|rate limit", re.I)),
    ("dns", re.compile(r"no such host|name resolution|nxdomain|lookup .* on .*:53", re.I)),
    ("pool", re.compile(r"pool exhausted|queuepool limit|obtain database connection", re.I)),
    ("retry", re.compile(r"retrying|after \d+ attempts", re.I)),
    ("timeout", re.compile(r"timed out|timeout", re.I)),
    ("exception", re.compile(r"Error:|Exception|Traceback|AttributeError|TypeError|KeyError", re.I)),
    ("oom", re.compile(r"out of memory|OOM", re.I)),
    ("cache_miss", re.compile(r"cache miss|rebuilding .* from database", re.I)),
    ("gc", re.compile(r"GC pause", re.I)),
    ("connection_refused", re.compile(r"connection refused|unavailable", re.I)),
    ("stale_read", re.compile(r"not found in index", re.I)),
    ("sla", re.compile(r"exceeds SLA", re.I)),
]


def template_of(message: str) -> str:
    return _NUM.sub("<n>", _HEX.sub("<id>", message))


def family_of(message: str) -> str:
    for name, rx in LOG_FAMILIES:
        if rx.search(message):
            return name
    return "other"


@dataclass
class LogCluster:
    service: str
    level: str
    template: str
    family: str
    count: int
    first_seen: datetime
    last_seen: datetime
    example: str
    per_minute: float


def cluster_logs(records: list[LogRecord]) -> list[LogCluster]:
    groups: dict[tuple[str, str, str], list[LogRecord]] = {}
    for r in records:
        groups.setdefault((r.service, r.level, template_of(r.message)), []).append(r)
    out = []
    for (svc, lvl, tpl), rs in groups.items():
        span_min = max((rs[-1].ts - rs[0].ts).total_seconds() / 60, 1)
        out.append(LogCluster(service=svc, level=lvl, template=tpl, family=family_of(tpl), count=len(rs),
                              first_seen=rs[0].ts, last_seen=rs[-1].ts, example=rs[0].message, per_minute=round(len(rs) / span_min, 2)))
    out.sort(key=lambda c: (-c.count, c.first_seen))
    return out


# ------------------------------------------------------------------------------ code risk analysis

CODE_RISKS: list[tuple[str, re.Pattern, str]] = [
    ("retry_policy", re.compile(r"max_attempts\s*=\s*\d+|backoff\s*=\s*None|retry", re.I), "changes retry behaviour"),
    ("unbounded_cache", re.compile(r"no eviction|_CACHE\[.*\]\s*=", re.I), "adds an in-process cache without eviction"),
    ("lock_order", re.compile(r"UPDATE .* SET .*\n.*UPDATE", re.I | re.S), "updates multiple tables in one transaction (lock ordering)"),
    ("null_handling", re.compile(r"^-.*if .* else", re.M), "removes a null/empty guard"),
    ("query_change", re.compile(r"SELECT|WHERE|JOIN", re.I), "changes a SQL query"),
    ("pool_config", re.compile(r"pool_size|DB_POOL", re.I), "changes database pool configuration"),
    ("timeout_config", re.compile(r"timeout", re.I), "changes a timeout"),
    ("cache_ttl", re.compile(r"ttl", re.I), "changes cache TTL"),
]


def code_risks(diff: str) -> list[tuple[str, str]]:
    found = []
    for key, rx, desc in CODE_RISKS:
        if rx.search(diff):
            found.append((key, desc))
    # a SQL change inside a multi-update transaction is better described as lock ordering
    keys = {k for k, _ in found}
    if "lock_order" in keys:
        found = [f for f in found if f[0] != "query_change"]
    return found

