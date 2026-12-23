from datetime import timedelta

from incident_commander.analysis.signals import code_risks, detect_anomaly, family_of
from incident_commander.domain.taxonomy import RootCauseCategory
from incident_commander.providers.base import MetricPoint, MetricSeries
from incident_commander.scenarios.builder import BASE_TIME
from incident_commander.scenarios import catalog


def _series(values, name="http.latency_p95_ms"):
    return MetricSeries(service="s", name=name, unit="ms",
                        points=[MetricPoint(ts=BASE_TIME + timedelta(minutes=i), value=v) for i, v in enumerate(values)])


def test_step_anomaly_onset():
    a = detect_anomaly(_series([100] * 40 + [400] * 20))
    assert a and a.onset == BASE_TIME + timedelta(minutes=40) and a.shape == "step" and a.end is None


def test_transient_anomaly_recovers():
    a = detect_anomaly(_series([100] * 30 + [500] * 4 + [100] * 30))
    assert a and a.shape == "transient" and a.end is not None


def test_gradual_growth():
    vals = [800] * 20 + [800 + 15 * i for i in range(60)]
    a = detect_anomaly(_series(vals, "container.memory_mb"))
    assert a and a.shape == "gradual"


def test_no_anomaly_on_noise():
    import random
    rng = random.Random(1)
    assert detect_anomaly(_series([100 * (1 + rng.gauss(0, 0.04)) for _ in range(100)])) is None


def test_log_families_and_code_risks():
    assert family_of("ERROR: deadlock detected") == "deadlock"
    assert family_of("429 Too Many Requests") == "429"
    assert family_of("lookup api.stripe.com on 10.0.0.10:53: no such host") == "dns"
    assert code_risks("-retry = RetryPolicy(max_attempts=3)\n+retry = RetryPolicy(max_attempts=10, backoff=None)")[0][0] == "retry_policy"


def test_scenarios_are_deterministic():
    a = catalog.redis_with_deploy_distractor()
    b = catalog.redis_with_deploy_distractor()
    assert a.model_dump() == b.model_dump()


def test_benchmark_covers_taxonomy_and_ids_unique():
    ss = catalog.list_scenarios()
    assert len({s.id for s in ss}) == len(ss) >= 15
    cats = {s.ground_truth.category for s in ss}
    assert RootCauseCategory.NO_FAULT_FOUND in cats and len(cats) >= 15


def test_public_summary_hides_answer():
    for s in catalog.list_scenarios():
        pub = s.public_summary()
        assert "ground_truth" not in pub
        assert s.ground_truth.category.value not in str(pub).lower().replace(" ", "_")


def test_every_scenario_has_symptom_after_window_start():
    for s in catalog.list_scenarios():
        assert s.reported_at > s.window_start
        assert all(l.ts <= s.reported_at for l in s.logs)
