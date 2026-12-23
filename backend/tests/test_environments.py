from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from incident_commander.api.app import create_app
from incident_commander.config import AppConfig
from incident_commander.providers.capture import TelemetryCapture, captured_providers
from incident_commander.scenarios.catalog import list_scenarios
from incident_commander.tools.runtime import ToolError


def example_capture():
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = now - timedelta(minutes=30)
    def series(service, metric, good, bad):
        return {"service": service, "name": metric, "unit": "ratio",
                "points": [{"ts": (start + timedelta(minutes=i)).isoformat(), "value": good if i < 20 else bad}
                           for i in range(30)]}
    return {"window_start": start.isoformat(), "reported_at": now.isoformat(),
            "metrics": [series("checkout-service", "http.error_rate", 0, 1),
                        series("orders-db", "db.available", 1, 0)], "logs": []}


def test_capture_provider_records_missing_sources():
    capture = TelemetryCapture.model_validate(example_capture())
    providers = captured_providers(capture)
    series = providers.telemetry.query_metric("orders-db", "db.available", capture.window_start, capture.reported_at)
    assert series.points[-1].value == 0
    with pytest.raises(ToolError, match="not collected"):
        providers.git.list_deployments(capture.window_start, capture.reported_at)
    with pytest.raises(ToolError, match="not collected"):
        providers.telemetry.get_traces("checkout-service", capture.window_start, capture.reported_at)


def test_environment_crud_and_capture_investigation(tmp_path, monkeypatch):
    monkeypatch.setenv("IC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("IC_DEMO_DELAY_MS", "0")
    monkeypatch.delenv("IC_LLM_MODEL", raising=False)
    app = create_app(AppConfig())
    with TestClient(app) as c:
        assert len(c.get("/api/scenarios").json()) == len(list_scenarios())
        env = c.post("/api/environments", json={"name": "Local sandbox"}).json()
        env_id = env["id"]
        assert env["capture"] is None
        assert c.post("/api/investigations", json={"environment_id": env_id, "description": "Checkout failed"}).status_code == 409
        assert c.post(f"/api/environments/{env_id}/capture", json={}).status_code == 422
        capture = c.post(f"/api/environments/{env_id}/capture", json=example_capture())
        assert capture.status_code == 201
        capture_id = capture.json()["capture_id"]
        assert c.patch(f"/api/environments/{env_id}", json={"name": "Renamed"}).json()["name"] == "Renamed"
        response = c.post("/api/investigations", json={"environment_id": env_id, "description": "Checkout errors",
                                                       "architecture": "multi_agent_critic"})
        assert response.status_code == 201
        inv_id = response.json()["id"]
        assert c.delete(f"/api/environments/{env_id}").status_code == 204
        app.state.manager.wait(inv_id, timeout=30)
        result = c.get(f"/api/investigations/{inv_id}").json()
        assert result["meta"]["status"] in ("awaiting_approval", "completed"), result["meta"]
        assert result["source"] == "capture" and result["meta"]["scenario_id"] == capture_id
        assert "answer_key" not in result
        assert any(e["service"] == "orders-db" and e["signal"] == "db.available" for e in result["evidence"])
        assert result["root_cause"]["category"] == "dependency_failure"
        if result["meta"]["status"] == "awaiting_approval":
            actions = result["pending_approval"]["actions"]
            assert c.post(f"/api/investigations/{inv_id}/approval",
                          json={"decisions": [{"action_id": a["id"], "decision": "reject"} for a in actions]}).status_code == 200
            app.state.manager.wait(inv_id, timeout=30)
        report = c.get(f"/api/investigations/{inv_id}/report.md")
        assert report.status_code == 200 and "Evidence source: captured telemetry" in report.text
