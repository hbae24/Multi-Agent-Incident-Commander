"""Remediation playbook: a fixed catalogue of *safe, reversible* actions per root cause.

The model never invents arbitrary production commands. It (or the heuristic reasoner) selects
from this catalogue, every action carries a risk level, and anything that changes production
requires explicit human approval before the (simulated) executor will touch it.
"""
from __future__ import annotations

from ..domain.models import Evidence, EvidenceType as ET, RemediationAction, Remediation, RootCause
from ..domain.taxonomy import HUMAN_LABEL, RootCauseCategory as C

PLAYBOOK: dict[C, dict[str, str]] = {
    C.REDIS_DEGRADATION: {"mitigation": "Fail Redis over to the healthy replica and temporarily raise the DB pool limit to absorb cache misses.",
                          "fix": "Move Redis off the noisy host (dedicated/memory-optimised nodes), add cache-miss load shedding and stampede protection."},
    C.CACHE_STAMPEDE: {"mitigation": "Enable request coalescing (single-flight) for product cache rebuilds and serve stale entries while refreshing.",
                       "fix": "Add TTL jitter to the cache warmer and probabilistic early refresh so keys never expire together."},
    C.DB_POOL_EXHAUSTION: {"mitigation": "Throttle or pause the client holding excess connections on {c} and temporarily raise the pool limit.",
                           "fix": "Give batch jobs a separate, capped pool on the read replica; add per-client connection limits (PgBouncer)."},
    C.MEMORY_LEAK: {"mitigation": "Roll back {c} to the previous version; rolling-restart pods to reclaim memory meanwhile.",
                    "fix": "Replace the unbounded in-process cache with an LRU/TTL cache and add a memory-growth alert."},
    C.SLOW_QUERY: {"mitigation": "Kill long-running instances of the slow query and enable the history endpoint's degraded mode.",
                   "fix": "Add an index on orders(customer_email, created_at DESC) via a concurrent migration and add a query-plan regression test."},
    C.THIRD_PARTY_DEGRADATION: {"mitigation": "Lower the payment call timeout with a circuit breaker and enable the queued-payment fallback; notify the vendor.",
                                "fix": "Add a secondary payment provider and a bulkhead so vendor latency cannot exhaust checkout resources."},
    C.BAD_CONFIG: {"mitigation": "Revert the configuration change on {c} to its previous value.",
                   "fix": "Validate configuration with schema/range checks in the config pipeline and require review for production changes."},
    C.RATE_LIMITING: {"mitigation": "Pause the batch job that is consuming the {c} quota and let checkout traffic recover.",
                      "fix": "Put a shared client-side rate limiter in front of {c} with priority for user-facing traffic."},
    C.RETRY_STORM: {"mitigation": "Roll back the retry-policy change on {c} (or disable retries via flag) to stop load amplification.",
                    "fix": "Restore exponential backoff with jitter, cap attempts, and add a retry budget/circuit breaker."},
    C.DB_DEADLOCK: {"mitigation": "Pause the newly deployed job that takes locks in a conflicting order.",
                    "fix": "Enforce a consistent lock order (orders → inventory) across all writers; add deadlock-retry with jitter."},
    C.TRAFFIC_SPIKE: {"mitigation": "Scale out the hot services beyond the current HPA max and enable edge rate limiting / waiting room.",
                      "fix": "Pre-scale for planned campaigns (marketing calendar → capacity plan) and load-test at 5x."},
    C.DNS_FAILURE: {"mitigation": "Roll back the CoreDNS ConfigMap change and restart CoreDNS pods.",
                    "fix": "Add DNS config validation and canary rollout for cluster DNS changes; alert on resolver error rate."},
    C.REPLICA_LAG: {"mitigation": "Cancel the backup on the replica and route freshness-sensitive reads to the primary.",
                    "fix": "Run backups on a dedicated replica and add lag-aware read routing."},
    C.QUEUE_BACKLOG: {"mitigation": "Scale order-worker back to its normal consumer count to drain the queue.",
                      "fix": "Guard autoscaler minimums with policy checks and alert on queue age, not just depth."},
    C.OOM_KILLED: {"mitigation": "Restore the previous memory limit for {c}.",
                   "fix": "Set limits from observed working-set (p99 + headroom) and validate resource changes in CI."},
    C.BAD_DEPLOYMENT: {"mitigation": "Roll back {c} to the previous release.",
                       "fix": "Fix the regression with a test that covers the failing input; gate releases with canary analysis."},
    C.CPU_SATURATION: {"mitigation": "Scale out {c}.", "fix": "Profile hot paths and right-size CPU requests."},
    C.DEPENDENCY_FAILURE: {"mitigation": "Restart / fail over {c}.", "fix": "Add redundancy and health-based routing for {c}."},
    C.CONTAINER_CRASH: {"mitigation": "Roll back the last change to {c}.", "fix": "Fix the crash and add startup probes."},
    C.NETWORK_TIMEOUT: {"mitigation": "Investigate network path to {c}.", "fix": "Add timeouts, retries with backoff and circuit breakers."},
}


def _a(i: int, kind, title, target, risk, rationale, approval=True, reversible=True, **params) -> RemediationAction:
    return RemediationAction(id=f"act-{i}", kind=kind, title=title, target=target, params=params, risk=risk,
                             requires_approval=approval, rationale=rationale, reversible=reversible)


def propose_remediation(rc: RootCause, evidence: list[Evidence]) -> Remediation:
    c, comp = rc.category, rc.affected_service
    deploys = [e for e in evidence if e.type == ET.DEPLOYMENT and e.service == comp]
    cfg = [e for e in evidence if e.type == ET.CONFIG_CHANGE and e.service == comp]
    code = [e for e in evidence if e.type == ET.CODE_CHANGE and e.metadata.get("risks")]
    imm: list[RemediationAction] = []
    perm: list[RemediationAction] = []
    if c == C.NO_FAULT_FOUND:
        perm.append(_a(1, "create_issue", "Tune availability alert to require multi-location probe failures", "observability", "low",
                       "Single-probe failures paged on-call without user impact.", approval=False))
        return Remediation(summary="No production change needed.", immediate=[], permanent=perm)

    if c == C.BAD_CONFIG and cfg:
        e = cfg[-1]
        imm.append(_a(1, "set_env_var", f"Revert {e.metadata['key']} to {e.metadata['old']!r} on {comp}", comp, "low",
                      f"Restores the value in place before {e.timestamp:%H:%M}.", key=e.metadata["key"], value=e.metadata["old"]))
    elif c in (C.BAD_DEPLOYMENT, C.MEMORY_LEAK, C.RETRY_STORM) and (deploys or code):
        d = deploys[-1] if deploys else None
        imm.append(_a(1, "rollback_deployment", f"Roll back {comp}" + (f" from {d.metadata['version']}" if d else ""), comp, "medium",
                      "Reverts the change that introduced the mechanism.", deploy_id=d.metadata.get("deploy_id") if d else None))
    elif c == C.REDIS_DEGRADATION:
        imm.append(_a(1, "failover", "Fail over redis-cache primary to replica", "redis-cache", "medium", "Moves traffic off the degraded host."))
        imm.append(_a(2, "scale_pool", "Temporarily raise orders-db pool limit 40 → 60 per service", "orders-db", "medium",
                      "Absorbs cache-miss fallback load while Redis recovers.", pool_size=60))
    elif c == C.DB_POOL_EXHAUSTION:
        top = next((e.metadata.get("top_client") for e in evidence if e.signal == "db.clients"), None) or "the batch client"
        imm.append(_a(1, "throttle_traffic", f"Pause/throttle {top} connections to orders-db", top, "low",
                      "Frees pool capacity for user-facing traffic.", max_connections=8))
        imm.append(_a(2, "scale_pool", "Temporarily raise orders-db max pool size", "orders-db", "medium", "Headroom while the job is paused.", pool_size=160))
    elif c == C.SLOW_QUERY:
        imm.append(_a(1, "kill_query", "Cancel long-running order-history queries", "orders-db", "low", "Releases DB CPU and connections."))
    elif c == C.THIRD_PARTY_DEGRADATION:
        imm.append(_a(1, "enable_feature_flag", "Enable payments circuit breaker + queued-payment fallback", "payments-service", "medium",
                      "Stops vendor latency from tying up checkout workers.", flag="payments.circuit_breaker"))
        imm.append(_a(2, "notify_vendor", f"Open priority ticket with {comp}", comp, "low", "Vendor status page lagged the impact.", approval=False))
    elif c == C.RATE_LIMITING:
        imm.append(_a(1, "throttle_traffic", "Pause order-worker backfill job", "order-worker", "low", "Returns the shared quota to checkout."))
    elif c == C.DB_DEADLOCK:
        imm.append(_a(1, "rollback_deployment", "Roll back order-worker stock batching release", "order-worker", "medium",
                      "Removes the conflicting lock order."))
    elif c == C.TRAFFIC_SPIKE:
        imm.append(_a(1, "scale_service", "Raise checkout-service HPA max 12 → 24", "checkout-service", "medium", "Adds capacity for legitimate demand.", max_replicas=24))
        imm.append(_a(2, "throttle_traffic", "Enable edge waiting room above 4,000 rps", "web-gateway", "medium", "Protects backends during the surge."))
    elif c == C.DNS_FAILURE:
        imm.append(_a(1, "rollback_deployment", "Revert CoreDNS ConfigMap (PR #1207) and restart CoreDNS", "coredns", "medium",
                      "Restores working upstream forwarding."))
    elif c == C.REPLICA_LAG:
        imm.append(_a(1, "kill_query", "Cancel the backup on orders-db-replica", "orders-db-replica", "low", "Lets WAL replay catch up."))
    elif c == C.QUEUE_BACKLOG:
        imm.append(_a(1, "scale_service", "Scale order-worker to 8 replicas", "order-worker", "low", "Drains the backlog.", replicas=8))
    elif c == C.OOM_KILLED:
        imm.append(_a(1, "set_env_var", f"Restore {comp} memory limit to 2Gi", comp, "low", "Limit is below the working set.", memory_limit="2Gi"))
    else:
        imm.append(_a(1, "restart_service", f"Rolling restart {comp}", comp, "medium", "Generic mitigation."))

    perm.append(_a(len(imm) + 1, "open_pull_request", f"PR: {PLAYBOOK.get(c, {}).get('fix', 'permanent fix').format(c=comp)[:90]}", comp, "low",
                   "Permanent fix; requires code review before merge.", reversible=True))
    perm.append(_a(len(imm) + 2, "create_issue", f"Post-incident review: {HUMAN_LABEL[c]} on {comp}", comp, "low",
                   "Track follow-ups and timeline.", approval=False))
    return Remediation(summary=PLAYBOOK.get(c, {}).get("mitigation", "Mitigate.").format(c=comp), immediate=imm, permanent=perm)


def pr_diff_for(rc: RootCause, evidence: list[Evidence]) -> str:
    """Generate a plausible (simulated) PR diff for the permanent fix."""
    code = [e for e in evidence if e.type == ET.CODE_CHANGE and e.metadata.get("risks") and e.service == rc.affected_service]
    if code and rc.category in (C.RETRY_STORM, C.MEMORY_LEAK, C.BAD_DEPLOYMENT, C.DB_DEADLOCK):
        diff = code[0].metadata.get("diff", "")
        inverted = []
        for line in diff.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                inverted.append("-" + line[1:])
            elif line.startswith("-") and not line.startswith("---"):
                inverted.append("+" + line[1:])
            else:
                inverted.append(line)
        return f"Revert {code[0].metadata.get('sha')} \"{code[0].metadata.get('message')}\"\n\n" + "\n".join(inverted)
    templates = {
        C.SLOW_QUERY: "--- /dev/null\n+++ migrations/20261118_orders_customer_email_idx.sql\n+CREATE INDEX CONCURRENTLY IF NOT EXISTS orders_customer_email_created_idx\n+  ON orders (customer_email, created_at DESC);\n",
        C.CACHE_STAMPEDE: "--- catalog/cache_warmer.py\n+++ catalog/cache_warmer.py\n-    redis.set(key, value, ex=3600)\n+    redis.set(key, value, ex=3600 + random.randint(0, 600))  # TTL jitter\n",
        C.BAD_CONFIG: "--- config/payments-service.yaml\n+++ config/payments-service.yaml\n+schema:\n+  PAYMENTS_PROVIDER_TIMEOUT_MS: {type: int, min: 1000, max: 30000}\n",
        C.DB_POOL_EXHAUSTION: "--- jobs/nightly_export.py\n+++ jobs/nightly_export.py\n-DATABASE_URL = env('ORDERS_DB_PRIMARY')\n-PARALLELISM = 64\n+DATABASE_URL = env('ORDERS_DB_REPLICA')\n+PARALLELISM = 8\n",
        C.OOM_KILLED: "--- k8s/inventory-service.yaml\n+++ k8s/inventory-service.yaml\n-            memory: 512Mi\n+            memory: 2Gi\n",
        C.QUEUE_BACKLOG: "--- terraform/order_worker.tf\n+++ terraform/order_worker.tf\n-  min_replicas = 1\n+  min_replicas = 6\n",
        C.DNS_FAILURE: "--- k8s/coredns-configmap.yaml\n+++ k8s/coredns-configmap.yaml\n-    forward . 10.9.9.9\n+    forward . /etc/resolv.conf\n",
    }
    return templates.get(rc.category, f"# Permanent fix for {HUMAN_LABEL[rc.category]} on {rc.affected_service}\n# (see incident report)\n")
