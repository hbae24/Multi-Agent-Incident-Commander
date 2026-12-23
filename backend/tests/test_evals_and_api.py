import time

import pytest
from fastapi.testclient import TestClient

from incident_commander.api.app import create_app
from incident_commander.config import AppConfig
from incident_commander.evals.benchmark import calibration, run_benchmark, summarize
from incident_commander.scenarios.catalog import list_scenarios


def test_calibration_math():
    rows = [{"confidence": 0.9, "correct": True}, {"confidence": 0.9, "correct": False},
            {"confidence": 0.1, "correct": False}, {"confidence": 0.1, "correct": False}]
    cal = calibration(rows, bins=5)
    assert cal["brier"] == pytest.approx((0.01 + 0.81 + 0.01 + 0.01) / 4)
    assert cal["ece"] == pytest.approx(0.5 * abs(0.9 - 0.5) + 0.5 * abs(0.1 - 0.0))


def test_scoring_on_subset():
    res = run_benchmark(["multi_agent"], ["redis-deploy-distractor", "false-alarm-probe"])
    rows = {r["scenario_id"]: r for r in res["runs"]}
    assert rows["false-alarm-probe"]["correct"] and rows["false-alarm-probe"]["evidence_key_signal_recall"] is None
    r = rows["redis-deploy-distractor"]
    assert r["predicted"] == "db_pool_exhaustion" and not r["correct"] and r["confident_wrong"]
    assert r["top3"]  # truth is still among the top-3 ranked hypotheses
    s = summarize(res["runs"])
    assert s["root_cause_accuracy"] == 0.5 and s["runs"] == 2


@pytest.mark.eval
def test_full_system_diagnoses_every_benchmark_scenario():
    """Evaluation test (heuristic reasoner): regression guard for the deterministic pipeline."""
    res = run_benchmark(["multi_agent_critic"])
    misses = [(r["scenario_id"], r["predicted"]) for r in res["runs"] if not r["correct"]]
    assert not misses, misses
    assert res["summary"]["multi_agent_critic"]["evidence_citations_valid"] == 1.0


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("IC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("IC_DEMO_DELAY_MS", "0")
    monkeypatch.delenv("IC_LLM_MODEL", raising=False)
    with TestClient(create_app(AppConfig())) as c:
        yield c


def _wait(c, inv, statuses, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        m = c.get(f"/api/investigations/{inv}").json()
        if m["meta"]["status"] in statuses:
            return m
        time.sleep(0.1)
    raise AssertionError("timeout")


def test_api_end_to_end(client):
    assert client.get("/api/health").json()["reasoner"] == "heuristic"
    assert len(client.get("/api/scenarios").json()) == len(list_scenarios())
    assert client.post("/api/investigations", json={"scenario_id": "nope"}).status_code == 404
    inv = client.post("/api/investigations", json={"scenario_id": "payments-bad-env"}).json()["id"]
    m = _wait(client, inv, {"awaiting_approval", "failed"})
    assert m["meta"]["status"] == "awaiting_approval" and m["pending_approval"]["actions"]
    assert m["node_status"]["approval"] == "interrupted" and m["answer_key"]["category"] == "bad_config"
    assert client.get(f"/api/investigations/{inv}/report.md").status_code == 409
    ids = [a["id"] for a in m["pending_approval"]["actions"]]
    r = client.post(f"/api/investigations/{inv}/approval", json={"decisions": [{"action_id": i, "decision": "approve"} for i in ids]})
    assert r.status_code == 200
    assert client.post(f"/api/investigations/{inv}/approval", json={"decisions": []}).status_code == 409  # cannot approve twice
    m = _wait(client, inv, {"completed", "failed"})
    assert m["approval"]["status"] == "approved"
    assert "Incorrect configuration" in client.get(f"/api/investigations/{inv}/report.md").text
    evs = client.get(f"/api/investigations/{inv}/events").json()
    kinds = {e["kind"] for e in evs}
    assert {"node_started", "tool_call", "evidence", "awaiting_approval", "investigation_completed"} <= kinds
    with client.stream("GET", f"/api/investigations/{inv}/stream") as s:
        body = "".join(s.iter_text())
    assert "event: end" in body and "event: node_started" in body
    assert client.delete(f"/api/investigations/{inv}").status_code == 204


def test_api_eval_run(client):
    run = client.post("/api/evals", json={"architectures": ["multi_agent_critic"], "scenario_ids": ["checkout-db-pool"]}).json()["id"]
    for _ in range(100):
        r = client.get(f"/api/evals/{run}").json()
        if r["status"] != "running":
            break
        time.sleep(0.1)
    assert r["status"] == "completed" and r["results"]["summary"]["multi_agent_critic"]["root_cause_accuracy"] == 1.0
