"""Root-cause taxonomy and causal knowledge.

A fixed taxonomy makes evaluation exact: a diagnosis is scored by category, not by
fuzzy text matching. The free-text statement still carries the specifics.
"""
from __future__ import annotations

from enum import Enum


class RootCauseCategory(str, Enum):
    DB_POOL_EXHAUSTION = "db_pool_exhaustion"
    MEMORY_LEAK = "memory_leak"
    BAD_DEPLOYMENT = "bad_deployment"
    REDIS_DEGRADATION = "redis_degradation"
    RATE_LIMITING = "rate_limiting"
    DB_DEADLOCK = "db_deadlock"
    BAD_CONFIG = "bad_config"  # incorrect environment variable / runtime config
    SLOW_QUERY = "slow_query"
    THIRD_PARTY_DEGRADATION = "third_party_degradation"
    CACHE_STAMPEDE = "cache_stampede"
    RETRY_STORM = "retry_storm"
    CPU_SATURATION = "cpu_saturation"
    QUEUE_BACKLOG = "queue_backlog"
    DEPENDENCY_FAILURE = "dependency_failure"
    NETWORK_TIMEOUT = "network_timeout"
    REPLICA_LAG = "replica_lag"
    TRAFFIC_SPIKE = "traffic_spike"
    CONTAINER_CRASH = "container_crash"
    OOM_KILLED = "oom_killed"
    DNS_FAILURE = "dns_failure"
    NO_FAULT_FOUND = "no_fault_found"  # the honest answer when evidence does not support any cause


HUMAN_LABEL: dict[RootCauseCategory, str] = {
    RootCauseCategory.DB_POOL_EXHAUSTION: "Database connection pool exhaustion",
    RootCauseCategory.MEMORY_LEAK: "Memory leak",
    RootCauseCategory.BAD_DEPLOYMENT: "Bad deployment",
    RootCauseCategory.REDIS_DEGRADATION: "Redis degradation",
    RootCauseCategory.RATE_LIMITING: "API rate limiting",
    RootCauseCategory.DB_DEADLOCK: "Database deadlock",
    RootCauseCategory.BAD_CONFIG: "Incorrect configuration / environment variable",
    RootCauseCategory.SLOW_QUERY: "Slow SQL query",
    RootCauseCategory.THIRD_PARTY_DEGRADATION: "Third-party API degradation",
    RootCauseCategory.CACHE_STAMPEDE: "Cache stampede",
    RootCauseCategory.RETRY_STORM: "Retry storm",
    RootCauseCategory.CPU_SATURATION: "CPU saturation",
    RootCauseCategory.QUEUE_BACKLOG: "Queue backlog",
    RootCauseCategory.DEPENDENCY_FAILURE: "Internal dependency failure",
    RootCauseCategory.NETWORK_TIMEOUT: "Network timeout",
    RootCauseCategory.REPLICA_LAG: "Database replica lag",
    RootCauseCategory.TRAFFIC_SPIKE: "Traffic spike",
    RootCauseCategory.CONTAINER_CRASH: "Container crash loop",
    RootCauseCategory.OOM_KILLED: "OOMKilled process",
    RootCauseCategory.DNS_FAILURE: "DNS resolution failure",
    RootCauseCategory.NO_FAULT_FOUND: "No fault found",
}

C = RootCauseCategory

# "A can cause B": used by the critic to decide whether hypothesis B is better explained as a
# downstream *symptom* of hypothesis A. This is domain knowledge, so it lives in code, not prompts.
CAN_CAUSE: dict[RootCauseCategory, set[RootCauseCategory]] = {
    C.REDIS_DEGRADATION: {C.DB_POOL_EXHAUSTION, C.CPU_SATURATION, C.NETWORK_TIMEOUT, C.SLOW_QUERY},
    C.CACHE_STAMPEDE: {C.DB_POOL_EXHAUSTION, C.CPU_SATURATION, C.SLOW_QUERY, C.NETWORK_TIMEOUT},
    C.THIRD_PARTY_DEGRADATION: {C.DB_POOL_EXHAUSTION, C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG, C.CPU_SATURATION},
    C.TRAFFIC_SPIKE: {C.CPU_SATURATION, C.DB_POOL_EXHAUSTION, C.QUEUE_BACKLOG, C.RATE_LIMITING, C.NETWORK_TIMEOUT, C.SLOW_QUERY},
    C.MEMORY_LEAK: {C.OOM_KILLED, C.CONTAINER_CRASH, C.CPU_SATURATION, C.NETWORK_TIMEOUT, C.DEPENDENCY_FAILURE},
    C.RETRY_STORM: {C.CPU_SATURATION, C.RATE_LIMITING, C.DB_POOL_EXHAUSTION, C.NETWORK_TIMEOUT, C.DEPENDENCY_FAILURE, C.THIRD_PARTY_DEGRADATION},
    C.SLOW_QUERY: {C.DB_POOL_EXHAUSTION, C.CPU_SATURATION, C.NETWORK_TIMEOUT},
    C.DB_DEADLOCK: {C.DB_POOL_EXHAUSTION, C.NETWORK_TIMEOUT},
    C.DB_POOL_EXHAUSTION: {C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG},
    C.BAD_CONFIG: {C.NETWORK_TIMEOUT, C.DEPENDENCY_FAILURE, C.DB_POOL_EXHAUSTION, C.CONTAINER_CRASH, C.RETRY_STORM, C.OOM_KILLED},
    C.DNS_FAILURE: {C.NETWORK_TIMEOUT, C.DEPENDENCY_FAILURE},
    C.OOM_KILLED: {C.CONTAINER_CRASH, C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG, C.DEPENDENCY_FAILURE},
    C.CONTAINER_CRASH: {C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG, C.DEPENDENCY_FAILURE},
    C.DEPENDENCY_FAILURE: {C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG},
    C.RATE_LIMITING: {C.QUEUE_BACKLOG, C.NETWORK_TIMEOUT},
    C.QUEUE_BACKLOG: set(),
    C.CPU_SATURATION: {C.NETWORK_TIMEOUT, C.QUEUE_BACKLOG},
    C.REPLICA_LAG: set(),
    C.NETWORK_TIMEOUT: set(),
    C.BAD_DEPLOYMENT: set(),  # handled specially: a deployment is usually the *vehicle* of a mechanism
}

# Mechanism-specific categories. When one of these cites the same code change as a
# generic "bad_deployment" hypothesis, the specific mechanism is the better root cause.
MECHANISM_SPECIFIC = {C.RETRY_STORM, C.DB_DEADLOCK, C.MEMORY_LEAK, C.SLOW_QUERY, C.BAD_CONFIG,
                      C.CACHE_STAMPEDE, C.DB_POOL_EXHAUSTION, C.OOM_KILLED}

# Signal families that must be present (somewhere in the evidence) for a category to be
# considered supported. Used by the critic as "what evidence would we expect to see?".
EXPECTED_SIGNALS: dict[RootCauseCategory, list[str]] = {
    C.REDIS_DEGRADATION: ["redis.latency_p99_ms"],
    C.CACHE_STAMPEDE: ["cache.hit_rate"],
    C.DB_POOL_EXHAUSTION: ["db.pool_utilization"],
    C.MEMORY_LEAK: ["container.memory_mb"],
    C.THIRD_PARTY_DEGRADATION: ["dependency.latency_p95_ms"],
    C.RATE_LIMITING: ["log:429"],
    C.DB_DEADLOCK: ["log:deadlock"],
    C.SLOW_QUERY: ["trace:db"],
    C.REPLICA_LAG: ["db.replica_lag_s"],
    C.CPU_SATURATION: ["container.cpu_pct"],
    C.TRAFFIC_SPIKE: ["http.rps"],
    C.QUEUE_BACKLOG: ["queue.depth"],
    C.DNS_FAILURE: ["log:dns"],
}
