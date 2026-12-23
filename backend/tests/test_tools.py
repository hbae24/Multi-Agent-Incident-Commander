from incident_commander.domain.models import EvidenceType


def test_least_privilege_denies_foreign_tool(make_ctx):
    ctx = make_ctx(agent="telemetry_investigator")
    assert ctx.call("inspect_commit", {"sha": "a1f9c3e"}) is None
    assert ctx.records[-1].status == "denied"
    assert ctx.used == 0  # denied calls do not consume budget


def test_budget_is_enforced(make_ctx):
    ctx = make_ctx(budget=2)
    assert ctx.call("query_metrics", {"service": "checkout-service"})
    assert ctx.call("query_metrics", {"service": "payments-service"})
    assert ctx.call("query_metrics", {"service": "web-gateway"}) is None
    assert ctx.records[-1].status == "budget_exceeded"


def test_invalid_args_are_rejected(make_ctx):
    ctx = make_ctx()
    assert ctx.call("query_metrics", {"metrics": ["http.rps"]}) is None  # missing service
    assert ctx.records[-1].status == "error" and "invalid arguments" in ctx.records[-1].error


def test_every_evidence_item_has_provenance(make_ctx):
    ctx = make_ctx()
    out = ctx.call("query_metrics", {"service": "checkout-service"})
    assert out and out.data["evidence_ids"]
    for e in ctx.evidence:
        assert e.tool_call_id == ctx.records[-1].id
        assert e.collected_by == "telemetry_investigator"


def test_metric_anomaly_detected_with_onset(make_ctx):
    ctx = make_ctx(agent="infrastructure_investigator")
    ctx.call("query_redis_health", {})
    lat = next(e for e in ctx.evidence if e.signal == "redis.latency_p99_ms")
    assert lat.type == EvidenceType.METRIC_ANOMALY
    assert lat.timestamp.strftime("%H:%M") in ("14:03", "14:04")


def test_normal_metric_produces_negative_evidence(make_ctx):
    ctx = make_ctx()
    ctx.call("query_metrics", {"service": "search-service", "metrics": ["http.rps"]})
    assert ctx.evidence[0].type == EvidenceType.METRIC_NORMAL


def test_transient_fault_is_retried(make_ctx):
    ctx = make_ctx(scenario_id="payments-third-party", agent="infrastructure_investigator")
    out = ctx.call("get_dependency_status", {"name": "stripe-api"})
    assert out is not None
    assert ctx.records[-1].attempts == 2 and ctx.records[-1].status == "ok"


def test_permanent_fault_becomes_tool_error_evidence(make_ctx):
    ctx = make_ctx(scenario_id="gateway-traffic-spike", agent="infrastructure_investigator")
    assert ctx.call("query_redis_health", {}) is None
    assert ctx.records[-1].status == "error"
    assert ctx.evidence[-1].type == EvidenceType.TOOL_ERROR  # missing data is recorded, not treated as healthy


def test_partial_results_are_flagged(make_ctx):
    ctx = make_ctx(scenario_id="checkout-memory-leak")
    out = ctx.call("search_logs", {"level": "WARN"})
    assert out.partial and ctx.records[-1].status == "partial"


def test_providers_clamp_to_reported_time(make_ctx, scenario):
    ctx = make_ctx()
    ctx.call("search_logs", {"level": "INFO"})
    assert all(e.timestamp <= scenario.reported_at for e in ctx.evidence)


def test_env_secrets_are_redacted(make_ctx):
    from incident_commander.tools.catalog import REGISTRY
    ctx = make_ctx(agent="infrastructure_investigator")
    ctx.providers.infrastructure.s.env_current["checkout-service"]["STRIPE_SECRET_KEY"] = "sk_live_123"
    out = ctx.call("inspect_environment", {"service": "checkout-service"})
    assert out.data["current"]["STRIPE_SECRET_KEY"] == "***"
    assert "inspect_environment" in REGISTRY
