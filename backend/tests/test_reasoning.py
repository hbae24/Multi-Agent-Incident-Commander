"""Critic and root-cause logic — the parts that decide symptom vs cause."""
import pytest
from pydantic import ValidationError

from incident_commander.agents.heuristic import plan_heuristic, run_code, run_infrastructure, run_telemetry
from incident_commander.agents.reasoning import (EvidenceIndex, build_root_cause, critic_review, detect_symptom,
                                                generate_hypotheses, rank_naive, symptom_onset)
from incident_commander.agents.playbook import PLAYBOOK, propose_remediation
from incident_commander.domain.models import Hypothesis, HypothesisStatus as HS
from incident_commander.domain.taxonomy import RootCauseCategory as C
from incident_commander.scenarios.catalog import get_scenario
from incident_commander.services.factory import incident_from_scenario


def _collect(make_ctx, sid):
    s = get_scenario(sid)
    plan = plan_heuristic(incident_from_scenario("t", s))
    ev = []
    for agent, fn in [("code_investigator", run_code), ("telemetry_investigator", run_telemetry),
                      ("infrastructure_investigator", run_infrastructure)]:
        ctx = make_ctx(sid, agent, budget=16)
        fn(ctx, plan)
        ev += ctx.evidence
    symptom = detect_symptom(EvidenceIndex(ev), plan.entry_service)
    return s, plan, ev, symptom


def test_planner_extracts_entry_service():
    for sid, entry in [("catalog-cache-stampede", "catalog-service"), ("worker-queue-backlog", "order-worker"),
                       ("search-replica-lag", "search-service"), ("inventory-oomkilled", "inventory-service")]:
        assert plan_heuristic(incident_from_scenario("t", get_scenario(sid))).entry_service == entry


def test_critic_rejects_deploy_that_landed_after_degradation(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "redis-deploy-distractor")
    hs, report = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    deploy = next(h for h in hs if h.category == C.BAD_DEPLOYMENT)
    assert deploy.status == HS.REJECTED
    assert any("after the symptom" in n or "before the deployment" in n for n in deploy.critic_notes)


def test_critic_reclassifies_pool_exhaustion_as_symptom_of_redis(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "redis-deploy-distractor")
    hs, _ = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    pool = next(h for h in hs if h.category == C.DB_POOL_EXHAUSTION)
    assert pool.status == HS.SYMPTOM and pool.explained_by == "h-redis_degradation-redis-cache"


def test_naive_ranking_picks_the_symptom(make_ctx):
    """Documents the failure mode the critic exists to fix."""
    s, plan, ev, symptom = _collect(make_ctx, "redis-deploy-distractor")
    top = rank_naive(generate_hypotheses(ev, plan.entry_service), symptom_onset(symptom))[0]
    assert top.category == C.DB_POOL_EXHAUSTION


def test_transient_blip_is_rejected(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "payments-dns")
    hs, _ = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    redis = next(h for h in hs if h.category == C.REDIS_DEGRADATION)
    assert redis.status == HS.REJECTED and any("transient" in n for n in redis.critic_notes)


def test_deployment_as_vehicle_yields_mechanism(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "inventory-retry-storm")
    hs, _ = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    rc = build_root_cause(hs, ev, symptom, True, PLAYBOOK)
    assert rc.category == C.RETRY_STORM
    assert any(c.component == "inventory-service" for c in rc.causal_chain)


def test_false_alarm_yields_no_fault(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "false-alarm-probe")
    assert symptom is None
    hs, _ = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    assert build_root_cause(hs, ev, symptom, True, PLAYBOOK).category == C.NO_FAULT_FOUND


def test_critic_requests_missing_evidence():
    """A hypothesis whose expected signal was never observed should trigger a routed evidence request."""
    from datetime import datetime, timezone
    h = Hypothesis(id="h-redis_degradation-redis-cache", category=C.REDIS_DEGRADATION, component="redis-cache",
                   statement="x", trigger_time=datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc), confidence=0.6)
    symptom = {"onset": "2026-11-18T14:05:00+00:00", "service": "checkout-service", "signal": "http.latency_p95_ms",
               "evidence_ids": [], "description": "x"}
    hs, report = critic_review([h], [], symptom, 1, 2)
    assert hs[0].status == HS.INCONCLUSIVE
    assert report.evidence_requests and report.evidence_requests[0].agent == "infrastructure_investigator"
    _, last = critic_review([h], [], symptom, 2, 2)
    assert last.evidence_requests == []  # bounded: no requests in the final round


def test_remediation_requires_approval_for_production_changes(make_ctx):
    s, plan, ev, symptom = _collect(make_ctx, "payments-bad-env")
    hs, _ = critic_review(generate_hypotheses(ev, plan.entry_service), ev, symptom, 1, 2)
    rc = build_root_cause(hs, ev, symptom, True, PLAYBOOK)
    rem = propose_remediation(rc, ev)
    act = rem.immediate[0]
    assert act.kind == "set_env_var" and act.params["value"] == "5000" and act.requires_approval


def test_schema_validation():
    with pytest.raises(ValidationError):
        Hypothesis(id="h", category="not_a_category", component="x", statement="y")
    with pytest.raises(ValidationError):
        Hypothesis(id="h", category=C.SLOW_QUERY, component="x", statement="y", confidence=1.5)
