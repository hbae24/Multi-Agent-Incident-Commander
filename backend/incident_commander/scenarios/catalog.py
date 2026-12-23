"""The synthetic incident benchmark.

Each scenario hides a known root cause behind realistic, partially misleading evidence. Distractors
are deliberate: deploys that land near an outage, transient blips that recovered, background errors,
vendor status pages that lag reality. Minute offsets are relative to 13:00 UTC on 2026-11-18.
"""
from __future__ import annotations

from functools import lru_cache

from ..domain.taxonomy import RootCauseCategory as C
from .builder import GroundTruth, Scenario, ScenarioBuilder, ramp, step


def _harmless_commit(b: ScenarioBuilder, sha: str, minute: float, service: str, message: str, path: str, diff: str):
    return b.commit(sha, minute, service, message, {path: diff})


def redis_with_deploy_distractor() -> Scenario:
    b = ScenarioBuilder("redis-deploy-distractor", "Checkout latency up 4x after release",
                        "Checkout latency increased 4x after our latest deployment. Investigate what happened.",
                        "checkout-service", seed=11, severity="sev1", difficulty="hard")
    b.effect("redis-cache", "redis.latency_p99_ms", ramp(63, 66, 46))
    b.effect("redis-cache", "cache.hit_rate", ramp(64, 67, 0.37))
    b.effect("orders-db", "db.pool_utilization", ramp(65, 68, 1.0))
    b.effect("orders-db", "db.active_connections", ramp(65, 68, 200))
    b.effect("orders-db", "db.query_latency_p95_ms", ramp(65, 69, 85))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(66, 70, 1080))
    b.effect("checkout-service", "http.error_rate", step(67, value=0.06))
    b.effect("catalog-service", "http.latency_p95_ms", ramp(64, 67, 420))
    b.effect("web-gateway", "http.latency_p95_ms", ramp(66, 70, 1150))
    b.db_clients_at(68, {"checkout-service": 120, "catalog-service": 58, "inventory-service": 16, "order-worker": 6})
    b.cache_notes.append("redis-cache-0: host CPU steal time 38% since 14:02 (noisy neighbour); INFO latencystats p99 46ms")
    b.infra_event(62, "redis-cache", "host_degradation", "Cloud provider: elevated CPU steal on host i-0a93 running redis-cache-0")
    b.logs_burst("checkout-service", "WARN", "cache miss, falling back to database key=cart:{id}", 64, 110, per_min=4)
    b.logs_burst("catalog-service", "WARN", "redis GET slow: {n}ms key=product:{id}", 63, 110, per_min=2)
    b.logs_burst("checkout-service", "ERROR", "database connection timeout: pool exhausted after 3000ms", 67, 110, per_min=6)
    b.deploy("dep-4471", "checkout-service", "v3.8.0", 70, 74, [
        _harmless_commit(b, "a1f9c3e", 52, "checkout-service", "Add gift-wrap option to checkout summary",
                         "web/components/Summary.tsx", "+  {giftWrap && <GiftWrapRow price={giftWrap.price} />}\n"),
        _harmless_commit(b, "b77d012", 55, "checkout-service", "Bump structlog 24.1.0 -> 24.2.0",
                         "requirements.txt", "-structlog==24.1.0\n+structlog==24.2.0\n")])
    return b.build(GroundTruth(category=C.REDIS_DEGRADATION, affected_services=["redis-cache"],
                               key_signals=["redis-cache:redis.latency_p99_ms", "redis-cache:cache.hit_rate"],
                               explanation="Noisy neighbour on the Redis host raised latency at 14:03; cache misses pushed load onto "
                                           "Postgres, saturating the pool by 14:08. The 14:14 deploy is a distractor.",
                               distractors=["checkout deploy v3.8.0 completed 11 minutes after Redis degraded"]))


def memory_leak() -> Scenario:
    b = ScenarioBuilder("checkout-memory-leak", "Checkout pods restarting, latency creeping up",
                        "Checkout pods keep restarting and p95 latency has been creeping up all afternoon. What's going on?",
                        "checkout-service", seed=12, difficulty="medium")
    b.deploy("dep-4402", "checkout-service", "v3.6.0", 18, 21, [
        b.commit("c0ffee1", 12, "checkout-service", "Cache customer pricing rules in-process for performance",
                 {"checkout/pricing.py": "+_PRICING_CACHE: dict[str, PricingRules] = {}\n+\n+def rules_for(customer_id):\n"
                                         "+    if customer_id not in _PRICING_CACHE:\n+        _PRICING_CACHE[customer_id] = load_rules(customer_id)  # no eviction\n"
                                         "+    return _PRICING_CACHE[customer_id]\n"})])
    b.effect("checkout-service", "container.memory_mb", ramp(21, 95, 1990, end=96), ramp(96, 135, 1700))
    b.effect("checkout-service", "container.cpu_pct", ramp(50, 95, 63))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(45, 95, 690))
    b.effect("checkout-service", "http.error_rate", step(96, value=0.035, until=99), step(104, value=0.03, until=107))
    b.logs_burst("checkout-service", "WARN", "GC pause {n}ms heap_used_pct=9{n}", 60, 110, per_min=2)
    b.container_event(96, "checkout-service", "OOMKilled", "container exceeded memory limit 2048Mi", pod="checkout-service-7d9f41")
    b.container_event(104, "checkout-service", "OOMKilled", "container exceeded memory limit 2048Mi", pod="checkout-service-7d9f42")
    b.fault("search_logs", "partial", times=1)
    return b.build(GroundTruth(category=C.MEMORY_LEAK, affected_services=["checkout-service"],
                               key_signals=["checkout-service:container.memory_mb", "checkout-service:code:unbounded_cache"],
                               explanation="v3.6.0 added an in-process cache with no eviction; memory grew linearly until pods were OOMKilled.",
                               distractors=["OOMKilled events are a symptom, not the cause"]))


def slow_sql() -> Scenario:
    b = ScenarioBuilder("orders-history-slow-sql", "Order history page timing out",
                        "The order history page is timing out for many customers. Other pages look fine.",
                        "checkout-service", seed=13)
    b.infra_event(34, "orders-db", "autoanalyze", "autovacuum: ANALYZE public.orders completed (rows≈52.1M); planner statistics updated")
    for m in (40, 60, 80, 100):
        b.slow_query(m, "SELECT * FROM orders WHERE customer_email = $1 ORDER BY created_at DESC LIMIT 50", 6100, 1800 + m,
                     plan="Seq Scan on orders (rows=52113004) Filter: (customer_email = $1); index orders_customer_id_idx not usable")
    b.trace_effect("checkout-service", "GET /api/orders/history", "SELECT orders by customer", 36, 6050)
    b.effect("checkout-service", "http.latency_p95_ms", ramp(36, 40, 1650))
    b.effect("checkout-service", "http.error_rate", step(38, value=0.025))
    b.effect("orders-db", "db.cpu_pct", ramp(36, 40, 78))
    b.effect("orders-db", "db.query_latency_p95_ms", ramp(36, 40, 900))
    b.effect("orders-db", "db.pool_utilization", ramp(36, 40, 0.64))
    b.logs_burst("checkout-service", "ERROR", "GET /api/orders/history 504 upstream timeout after 5000ms", 38, 110, per_min=3)
    b.deploy("dep-4390", "search-service", "v2.2.1", 30, 33, [
        _harmless_commit(b, "d4e5f60", 20, "search-service", "Tune ranking weights for seasonal boost",
                         "search/ranking.yaml", "-seasonal_boost: 1.1\n+seasonal_boost: 1.25\n")])
    return b.build(GroundTruth(category=C.SLOW_QUERY, affected_services=["orders-db", "checkout-service"],
                               key_signals=["orders-db:trace:db", "orders-db:db.slow_query"],
                               explanation="Fresh planner statistics flipped the order-history query to a sequential scan over 52M rows (~6s).",
                               distractors=["search-service deploy shortly before onset"]))


def third_party() -> Scenario:
    b = ScenarioBuilder("payments-third-party", "Checkout slow, payments failing",
                        "Checkout latency is up 3x and some payments are failing. Investigate.", "checkout-service", seed=14,
                        severity="sev1")
    b.effect("stripe-api", "dependency.latency_p95_ms", ramp(48, 52, 2450))
    b.effect("stripe-api", "dependency.error_rate", step(52, value=0.04))
    b.effect("payments-service", "http.latency_p95_ms", ramp(49, 53, 2650))
    b.effect("payments-service", "http.error_rate", step(53, value=0.05))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(50, 55, 2900))
    b.effect("checkout-service", "http.error_rate", step(54, value=0.05))
    b.effect("orders-db", "db.pool_utilization", ramp(53, 58, 0.83))
    b.trace_effect("checkout-service", "POST /api/checkout", "POST /v1/payment_intents", 50, 2400)
    b.trace_effect("checkout-service", "POST /api/checkout", "POST /payments/intent", 50, 2500)
    b.logs_burst("payments-service", "ERROR", "stripe request timed out after 3000ms idempotency_key={id}", 52, 110, per_min=4)
    b.logs_burst("payments-service", "WARN", "stripe latency elevated p95={ms}ms", 49, 110, per_min=1)
    b.vendor_status["stripe-api"] = [{"posted_minute": 75, "title": "Investigating elevated latency on PaymentIntents API", "status": "investigating"}]
    b.deploy("dep-4480", "checkout-service", "v3.9.0", 54, 57, [
        _harmless_commit(b, "e81aa02", 40, "checkout-service", "Copy: clarify shipping estimate wording",
                         "web/i18n/en.json", '-"ship_eta": "Arrives in {d} days"\n+"ship_eta": "Estimated arrival: {d} days"\n')])
    b.fault("get_dependency_status", "timeout", times=1)
    return b.build(GroundTruth(category=C.THIRD_PARTY_DEGRADATION, affected_services=["stripe-api"],
                               key_signals=["stripe-api:dependency.latency_p95_ms", "checkout-service:trace:dependency"],
                               explanation="Stripe latency rose at 13:48, before payments (13:49) and checkout (13:50). Vendor status posted 27 min later.",
                               distractors=["checkout deploy v3.9.0 completed after degradation began"]))


def bad_env_var() -> Scenario:
    b = ScenarioBuilder("payments-bad-env", "Intermittent 500s at checkout",
                        "Users are receiving intermittent 500 errors at checkout. Determine the most likely root cause.",
                        "checkout-service", seed=15)
    b.env_change(52, "payments-service", "PAYMENTS_PROVIDER_TIMEOUT_MS", "50", actor="config-service (CHG-2211 by j.doe)")
    b.effect("payments-service", "http.error_rate", step(52, value=0.31))
    b.effect("payments-service", "http.latency_p95_ms", step(52, value=95))
    b.effect("checkout-service", "http.error_rate", step(53, value=0.18))
    b.effect("stripe-api", "dependency.request_rate", step(52, factor=1.3))
    b.effect("redis-cache", "redis.latency_p99_ms", ramp(20, 21, 9, end=24))
    b.logs_burst("payments-service", "ERROR", "stripe request aborted: client timeout 50ms exceeded idempotency_key={id}", 52, 110, per_min=6)
    b.logs_burst("checkout-service", "ERROR", "payment authorization failed: upstream 502 from payments-service", 53, 110, per_min=5)
    b.deploy("dep-4455", "inventory-service", "v1.14.2", 45, 48, [
        _harmless_commit(b, "f00d123", 30, "inventory-service", "Refactor stock reservation into repository class",
                         "inventory/repo.py", "-def reserve(sku, qty):\n+class StockRepo:\n+    def reserve(self, sku, qty):\n")])
    return b.build(GroundTruth(category=C.BAD_CONFIG, affected_services=["payments-service"],
                               key_signals=["payments-service:config:PAYMENTS_PROVIDER_TIMEOUT_MS", "payments-service:log:timeout"],
                               explanation="A config push set PAYMENTS_PROVIDER_TIMEOUT_MS=50 (was 5000); every slow-ish Stripe call is aborted.",
                               distractors=["inventory-service deploy 4 minutes earlier", "transient Redis blip at 13:20"]))


def db_pool() -> Scenario:
    b = ScenarioBuilder("checkout-db-pool", "Checkout requests timing out",
                        "Checkout requests are timing out. Investigate.", "checkout-service", seed=16, severity="sev1")
    b.log(41, "analytics-worker", "INFO", "starting full orders export job=nightly-export parallelism=64 target=orders-db (primary)")
    b.effect("analytics-worker", "worker.throughput_per_min", step(41, value=900))
    b.effect("analytics-worker", "container.cpu_pct", ramp(41, 43, 81))
    b.effect("orders-db", "db.pool_utilization", ramp(41, 44, 1.0))
    b.effect("orders-db", "db.active_connections", ramp(41, 44, 120))
    b.effect("orders-db", "db.query_latency_p95_ms", ramp(42, 45, 60))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(43, 46, 3100))
    b.effect("checkout-service", "http.error_rate", step(44, value=0.09))
    b.effect("inventory-service", "http.error_rate", step(45, value=0.04))
    b.db_clients_at(43, {"analytics-worker": 64, "checkout-service": 40, "inventory-service": 10, "catalog-service": 4, "order-worker": 2})
    b.logs_burst("checkout-service", "ERROR", "could not obtain database connection within 3000ms (pool exhausted)", 44, 110, per_min=6)
    b.logs_burst("inventory-service", "ERROR", "sqlalchemy.exc.TimeoutError: QueuePool limit reached, connection timed out", 45, 110, per_min=2)
    b.deploy("dep-4421", "catalog-service", "v5.1.3", 35, 37, [
        _harmless_commit(b, "1234abc", 25, "catalog-service", "Add alt text to product images", "web/ProductImage.tsx", "+  alt={product.name}\n")])
    return b.build(GroundTruth(category=C.DB_POOL_EXHAUSTION, affected_services=["orders-db", "analytics-worker"],
                               key_signals=["orders-db:db.pool_utilization", "orders-db:db.clients"],
                               explanation="The nightly export opened 64 connections against the primary, exhausting the shared pool.",
                               distractors=["catalog deploy 6 minutes before onset"]))


def rate_limit() -> Scenario:
    b = ScenarioBuilder("shipping-rate-limit", "Shipping quote unavailable at checkout",
                        "Checkout is failing for a portion of users with 'shipping quote unavailable'.", "checkout-service", seed=17)
    b.log(50, "order-worker", "INFO", "starting address re-validation backfill batch=50000 concurrency=40")
    b.effect("shipping-api", "dependency.request_rate", step(50, factor=4.2))
    b.effect("shipping-api", "dependency.error_rate", step(52, value=0.38))
    b.effect("checkout-service", "http.error_rate", step(52, value=0.11))
    b.effect("order-worker", "worker.throughput_per_min", step(50, factor=2.5))
    b.logs_burst("checkout-service", "ERROR", "shipping quote failed: 429 Too Many Requests (rate limit 200 req/s exceeded) retry_after=30", 52, 110, per_min=5)
    b.logs_burst("order-worker", "WARN", "429 from shipping-api, backing off {n}ms", 52, 110, per_min=3)
    b.deploy("dep-4377", "checkout-service", "v3.5.2", 20, 23, [
        _harmless_commit(b, "9a8b7c6", 10, "checkout-service", "Copy changes on payment step", "web/i18n/en.json", '-"pay": "Pay"\n+"pay": "Pay now"\n')])
    return b.build(GroundTruth(category=C.RATE_LIMITING, affected_services=["shipping-api", "order-worker"],
                               key_signals=["checkout-service:log:429", "shipping-api:dependency.error_rate"],
                               explanation="A backfill in order-worker quadrupled calls to the shipping API, which began returning 429s.",
                               distractors=["shipping-api error rate looks like vendor degradation, but latency is normal"]))


def cache_stampede() -> Scenario:
    b = ScenarioBuilder("catalog-cache-stampede", "Product pages and checkout slow",
                        "Product pages and checkout became very slow around 14:00. Investigate.", "catalog-service", seed=18)
    b.log(0.05, "catalog-service", "INFO", "cache-warmer: populated 38112 product keys ttl=3600s")
    b.cache_notes.append("keyspace: 38,112 keys matching product:* were written by cache-warmer at 13:00:03 with identical TTL=3600s")
    b.effect("redis-cache", "cache.hit_rate", ramp(60, 61, 0.21), ramp(72, 95, 0.88))
    b.effect("orders-db", "db.query_latency_p95_ms", ramp(60, 62, 460))
    b.effect("orders-db", "db.cpu_pct", ramp(60, 62, 96))
    b.effect("orders-db", "db.pool_utilization", ramp(61, 63, 0.97))
    b.effect("catalog-service", "http.latency_p95_ms", ramp(60, 62, 2300))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(61, 64, 1500))
    b.effect("web-gateway", "http.latency_p95_ms", ramp(61, 64, 2100))
    b.logs_burst("catalog-service", "WARN", "cache miss: rebuilding product:{id} from database (concurrent rebuilds={n})", 60, 95, per_min=10)
    b.logs_burst("catalog-service", "ERROR", "database query timeout while rebuilding product cache key=product:{id}", 61, 90, per_min=3)
    b.deploy("dep-4466", "web-gateway", "v12.0.4", 55, 58, [
        _harmless_commit(b, "77ee001", 45, "web-gateway", "Rotate TLS certificate bundle", "deploy/certs/bundle.pem", "-----BEGIN CERTIFICATE----- (rotated)\n")])
    return b.build(GroundTruth(category=C.CACHE_STAMPEDE, affected_services=["catalog-service", "redis-cache"],
                               key_signals=["redis-cache:cache.hit_rate", "redis-cache:cache.keyspace"],
                               explanation="38k product keys shared one TTL and expired at 14:00 together; concurrent rebuilds hammered Postgres.",
                               distractors=["web-gateway deploy completed 2 minutes before onset", "Redis itself is healthy"]))


def retry_storm() -> Scenario:
    b = ScenarioBuilder("inventory-retry-storm", "Checkout errors, inventory CPU pegged",
                        "Checkout error rate spiked and inventory-service is pegged at 100% CPU.", "checkout-service", seed=19,
                        severity="sev1", difficulty="hard")
    b.deploy("dep-4410", "checkout-service", "v3.4.0", 20, 23, [
        b.commit("5eed5ee", 8, "checkout-service", "Make inventory client more resilient",
                 {"checkout/clients/inventory.py": "-retry = RetryPolicy(max_attempts=3, backoff=ExponentialBackoff(base_ms=100))\n"
                                                   "+retry = RetryPolicy(max_attempts=10, backoff=None)  # retry immediately\n"})])
    b.infra_event(50, "inventory-service", "node_drain", "node ip-10-2-3-4 drained for kernel patch: 2/6 inventory pods rescheduled")
    b.effect("inventory-service", "http.latency_p95_ms", step(50, value=900, until=52), ramp(52, 55, 4200))
    b.effect("inventory-service", "http.rps", step(51, factor=8))
    b.effect("inventory-service", "container.cpu_pct", ramp(51, 53, 99))
    b.effect("inventory-service", "http.error_rate", step(53, value=0.4))
    b.effect("checkout-service", "http.error_rate", step(53, value=0.22))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(52, 55, 2600))
    b.logs_burst("checkout-service", "WARN", "retrying inventory reservation attempt={n}/10 backoff=0ms", 51, 110, per_min=12)
    b.logs_burst("checkout-service", "ERROR", "inventory reservation failed after 10 attempts", 53, 110, per_min=4)
    return b.build(GroundTruth(category=C.RETRY_STORM, affected_services=["checkout-service", "inventory-service"],
                               key_signals=["checkout-service:code:retry_policy", "inventory-service:http.rps", "checkout-service:log:retry"],
                               explanation="v3.4.0 removed retry backoff; a brief inventory blip during a node drain was amplified 8x by retries.",
                               distractors=["inventory CPU saturation is a symptom", "node drain was routine"]))


def deadlock() -> Scenario:
    b = ScenarioBuilder("orders-deadlock", "Intermittent checkout 500s",
                        "Intermittent 500 errors on checkout since early afternoon. Investigate.", "checkout-service", seed=20)
    b.deploy("dep-4433", "order-worker", "v1.9.0", 38, 40, [
        b.commit("dead10c", 30, "order-worker", "Batch stock adjustments in a single transaction",
                 {"worker/stock.py": "+with db.transaction():\n+    db.execute('UPDATE inventory SET reserved = reserved - :q WHERE sku = :sku')\n"
                                     "+    db.execute('UPDATE orders SET status = :s WHERE id = :id')  # lock order: inventory -> orders\n"})])
    b.effect("orders-db", "db.deadlocks_per_min", step(41, value=14))
    b.effect("checkout-service", "http.error_rate", step(41, value=0.05))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(41, 44, 610))
    b.effect("orders-db", "db.pool_utilization", ramp(41, 45, 0.7))
    b.logs_burst("checkout-service", "ERROR", "psycopg.errors.DeadlockDetected: deadlock detected DETAIL: Process {n} waits for ShareLock on transaction; blocked by process", 41, 110, per_min=4)
    b.logs_burst("order-worker", "ERROR", "deadlock detected while adjusting stock; transaction rolled back", 41, 110, per_min=2)
    b.effect("redis-cache", "redis.evictions_per_min", step(70, value=90, until=72))
    b.deploy("dep-4437", "payments-service", "v2.7.1", 42, 44, [
        _harmless_commit(b, "abcd999", 33, "payments-service", "Add metrics label for card brand", "payments/metrics.py", "+    labels['brand'] = card.brand\n")])
    return b.build(GroundTruth(category=C.DB_DEADLOCK, affected_services=["orders-db", "order-worker"],
                               key_signals=["orders-db:db.deadlocks_per_min", "checkout-service:log:deadlock"],
                               explanation="order-worker v1.9.0 locks inventory then orders; checkout locks orders then inventory → deadlocks.",
                               distractors=["payments deploy just after onset", "Redis eviction blip at 14:10"]))


def traffic_spike() -> Scenario:
    b = ScenarioBuilder("gateway-traffic-spike", "Whole site slow",
                        "The whole site is slow right now. Investigate.", "web-gateway", seed=21)
    b.infra_event(44, "web-gateway", "campaign", "Marketing: Black Friday early-access email sent to 2.1M subscribers")
    b.effect("web-gateway", "http.rps", ramp(45, 50, 4200))
    b.effect("checkout-service", "http.rps", ramp(45, 50, 1900))
    b.effect("catalog-service", "http.rps", ramp(45, 50, 6400))
    b.effect("checkout-service", "container.cpu_pct", ramp(47, 52, 97))
    b.effect("catalog-service", "container.cpu_pct", ramp(47, 52, 92))
    b.effect("checkout-service", "http.latency_p95_ms", ramp(48, 53, 1800))
    b.effect("web-gateway", "http.latency_p95_ms", ramp(48, 53, 2100))
    b.effect("web-gateway", "http.error_rate", step(52, value=0.03))
    b.effect("orders-db", "db.pool_utilization", ramp(48, 53, 0.9))
    b.effect("order-events", "queue.depth", ramp(50, 110, 2400))
    b.infra_event(52, "checkout-service", "autoscaler", "HPA checkout-service at max replicas 12/12")
    b.fault("query_redis_health", "error", times=99)
    return b.build(GroundTruth(category=C.TRAFFIC_SPIKE, affected_services=["web-gateway", "checkout-service"],
                               key_signals=["web-gateway:http.rps"],
                               explanation="A marketing email drove 4.6x traffic; CPU saturation and queue growth are downstream symptoms.",
                               distractors=["CPU saturation", "queue backlog", "Redis health tool unavailable"]))


def dns_failure() -> Scenario:
    b = ScenarioBuilder("payments-dns", "Every payment attempt failing",
                        "Checkout is returning 500s for every payment attempt. Investigate.", "checkout-service", seed=22, severity="sev1")
    b.infra_event(57, "coredns", "config_change", "ConfigMap kube-system/coredns updated: forward upstream changed (platform-bot, PR #1207)")
    b.effect("coredns", "dns.error_rate", step(58, value=0.62))
    b.effect("coredns", "dns.latency_ms", step(58, value=41))
    b.effect("payments-service", "http.error_rate", step(58, value=0.7))
    b.effect("checkout-service", "http.error_rate", step(58, value=0.25))
    b.effect("stripe-api", "dependency.request_rate", step(58, factor=0.1))
    b.effect("redis-cache", "redis.latency_p99_ms", ramp(20, 21, 30, end=25))
    b.logs_burst("payments-service", "ERROR", "dial tcp: lookup api.stripe.com on 10.0.0.10:53: no such host", 58, 110, per_min=8)
    b.logs_burst("checkout-service", "ERROR", "payments-service.internal: Temporary failure in name resolution", 58, 110, per_min=4)
    return b.build(GroundTruth(category=C.DNS_FAILURE, affected_services=["coredns"],
                               key_signals=["coredns:dns.error_rate", "payments-service:log:dns"],
                               explanation="A CoreDNS config change broke upstream forwarding; lookups for api.stripe.com fail.",
                               distractors=["Redis latency blip at 13:20 that fully recovered"]))


def replica_lag() -> Scenario:
    b = ScenarioBuilder("search-replica-lag", "Recent orders missing from search",
                        "Customers say orders they just placed are missing from order search.", "search-service", seed=23, difficulty="easy")
    b.infra_event(38, "orders-db-replica", "maintenance", "pg_dump backup started on orders-db-replica (max_standby_streaming_delay=-1)")
    b.effect("orders-db-replica", "db.replica_lag_s", ramp(40, 100, 340))
    b.effect("search-service", "http.error_rate", step(45, value=0.04))
    b.logs_burst("search-service", "WARN", "order not found in index order_id={id} created_age_s={n}", 45, 110, per_min=3)
    b.deploy("dep-4490", "search-service", "v2.3.0", 60, 62, [
        _harmless_commit(b, "5ea2c40", 50, "search-service", "Highlight matched SKU in results", "web/SearchResult.tsx", "+  <mark>{match}</mark>\n")])
    return b.build(GroundTruth(category=C.REPLICA_LAG, affected_services=["orders-db-replica"],
                               key_signals=["orders-db-replica:db.replica_lag_s"],
                               explanation="A backup on the replica paused WAL replay; search reads stale data.",
                               distractors=["search-service deploy after onset"]))


def queue_backlog() -> Scenario:
    b = ScenarioBuilder("worker-queue-backlog", "Order confirmations delayed",
                        "Order confirmation emails are delayed by over 30 minutes.", "order-worker", seed=24, difficulty="easy")
    b.infra_event(35, "order-worker", "autoscaler_config", "HPA order-worker minReplicas changed 6 → 1 (terraform apply, PR #882)")
    b.container_event(36, "order-worker", "ScaledDown", "5 pods terminated by HPA")
    b.effect("order-events", "queue.consumer_count", step(36, value=1))
    b.effect("order-worker", "worker.throughput_per_min", step(36, factor=0.17))
    b.effect("order-events", "queue.depth", ramp(36, 110, 18000))
    b.logs_burst("order-worker", "WARN", "message age exceeds SLA age_s={n}", 60, 110, per_min=2)
    b.effect("email-api", "dependency.latency_p95_ms", step(70, value=600, until=73))
    return b.build(GroundTruth(category=C.QUEUE_BACKLOG, affected_services=["order-worker", "order-events"],
                               key_signals=["order-events:queue.depth", "order-events:queue.consumer_count"],
                               explanation="Consumers scaled from 6 to 1 by a Terraform change; the queue backs up.",
                               distractors=["email-api latency blip at 14:10"]))


def oom_killed() -> Scenario:
    b = ScenarioBuilder("inventory-oomkilled", "inventory-service crashing",
                        "inventory-service keeps crashing and checkout stock checks are failing.", "inventory-service", seed=25)
    b.infra_event(47, "inventory-service", "resources_change", "Deployment inventory-service resources updated: memory limit 2Gi → 512Mi (kubectl apply by ops@shop.io)")
    for m in (48, 50.5, 53, 56, 59, 63, 67, 72, 78, 85, 92, 100, 108):
        b.container_event(m, "inventory-service", "OOMKilled", "container exceeded memory limit 512Mi")
    b.container_event(55, "inventory-service", "CrashLoopBackOff", "back-off restarting failed container")
    b.effect("inventory-service", "container.memory_mb", step(48, value=505))
    b.effect("inventory-service", "http.error_rate", step(48, value=0.45))
    b.effect("checkout-service", "http.error_rate", step(48.5, value=0.12))
    b.logs_burst("checkout-service", "ERROR", "inventory-service unavailable: connection refused", 48, 110, per_min=5)
    return b.build(GroundTruth(category=C.OOM_KILLED, affected_services=["inventory-service"],
                               also_accept=[C.BAD_CONFIG, C.CONTAINER_CRASH],
                               key_signals=["inventory-service:container:OOMKilled"],
                               explanation="Memory limit was lowered below the working set; pods are OOMKilled on start-up. No gradual growth.",
                               distractors=["looks like a memory leak, but there is no gradual growth"]))


def bad_deployment() -> Scenario:
    b = ScenarioBuilder("checkout-bad-deploy", "500s after afternoon release",
                        "Checkout 500 errors jumped right after this afternoon's release.", "checkout-service", seed=26, difficulty="easy")
    b.deploy("dep-4501", "checkout-service", "v3.10.0", 61, 64, [
        b.commit("bada55e", 50, "checkout-service", "Refactor address normalization",
                 {"checkout/address.py": "-    line2 = address.line2.strip() if address.line2 else ''\n+    line2 = address.line2.strip()\n"})])
    b.effect("checkout-service", "http.error_rate", step(64, value=0.14))
    b.logs_burst("checkout-service", "ERROR", "AttributeError: 'NoneType' object has no attribute 'strip' in normalize_address (checkout/address.py:42) version=v3.10.0", 64, 110, per_min=8)
    b.effect("redis-cache", "redis.evictions_per_min", step(50, value=60, until=56))
    b.effect("stripe-api", "dependency.latency_p95_ms", step(30, value=420, until=33))
    return b.build(GroundTruth(category=C.BAD_DEPLOYMENT, affected_services=["checkout-service"],
                               key_signals=["checkout-service:deploy", "checkout-service:log:exception"],
                               explanation="v3.10.0 removed a None check; orders without address line 2 raise AttributeError.",
                               distractors=["Redis eviction bump", "Stripe latency wobble"]))


def false_alarm() -> Scenario:
    b = ScenarioBuilder("false-alarm-probe", "Availability alert fired twice",
                        "PagerDuty fired 'checkout availability < 99%' twice in the last hour. Is something actually wrong?",
                        "checkout-service", seed=27, severity="sev3", difficulty="medium")
    b.log(70, "web-gateway", "WARN", "synthetic probe us-east-2b: TLS handshake timeout to checkout canary")
    b.log(92, "web-gateway", "WARN", "synthetic probe us-east-2b: TLS handshake timeout to checkout canary")
    b.deploy("dep-4495", "checkout-service", "v3.9.2", 50, 53, [
        _harmless_commit(b, "fa15e00", 40, "checkout-service", "Update dependency: pydantic 2.12.4 -> 2.12.5", "requirements.txt", "-pydantic==2.12.4\n+pydantic==2.12.5\n")])
    return b.build(GroundTruth(category=C.NO_FAULT_FOUND, affected_services=["none"], key_signals=[],
                               explanation="Only a single flaky synthetic probe location failed; real traffic metrics are healthy.",
                               distractors=["recent deploy", "alert fired twice"]))


BUILDERS = [redis_with_deploy_distractor, memory_leak, slow_sql, third_party, bad_env_var, db_pool, rate_limit,
            cache_stampede, retry_storm, deadlock, traffic_spike, dns_failure, replica_lag, queue_backlog, oom_killed,
            bad_deployment, false_alarm]


@lru_cache(maxsize=None)
def _all() -> dict[str, Scenario]:
    out = {}
    for fn in BUILDERS:
        s = fn()
        out[s.id] = s
    return out


def get_scenario(sid: str) -> Scenario:
    try:
        return _all()[sid]
    except KeyError as e:
        raise KeyError(f"unknown scenario {sid!r}") from e


def list_scenarios() -> list[Scenario]:
    return list(_all().values())
