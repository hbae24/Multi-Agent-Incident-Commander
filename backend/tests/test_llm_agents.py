"""LLM-path tests with a scripted fake model: tool loop, validation, hallucination guards, fallback."""
from langgraph.checkpoint.memory import InMemorySaver

from incident_commander.agents.heuristic import plan_heuristic
from incident_commander.agents.llm_agents import LLMReasoner
from incident_commander.graph.build import build_graph
from incident_commander.graph.state import Settings
from incident_commander.llm.client import ChatResult, ScriptedChatClient, ToolCall
from incident_commander.scenarios.catalog import get_scenario
from incident_commander.services.factory import incident_from_scenario, make_context


def test_tool_loop_validates_citations(make_ctx):
    s = get_scenario("redis-deploy-distractor")
    plan = plan_heuristic(incident_from_scenario("t", s))
    ctx = make_ctx(agent="infrastructure_investigator", budget=5)
    client = ScriptedChatClient(
        chat_responses=[ChatResult(content="", tool_calls=[ToolCall("c1", "query_redis_health", {})]),
                        ChatResult(content="", tool_calls=[ToolCall("c2", "inspect_commit", {"sha": "a1f9c3e"})]),  # not permitted
                        ChatResult(content="enough")],
        structured_responses=[{
            "summary": "redis slow",
            "findings": [{"kind": "observation", "statement": "Redis p99 rose", "evidence_ids": ["ev-inf-001"], "confidence": 0.9},
                         {"kind": "observation", "statement": "Invented fact", "evidence_ids": ["ev-fake-999"], "confidence": 0.9}],
            "hypotheses": [{"category": "redis_degradation", "component": "redis-cache", "statement": "redis",
                            "supporting_evidence": ["ev-inf-001", "ev-fake-1"], "confidence": 0.7},
                           {"category": "bad_deployment", "component": "checkout-service", "statement": "made up",
                            "supporting_evidence": ["ev-nope"], "confidence": 0.9}]}])
    calls = []
    r = LLMReasoner(client, calls.append)
    rep = r.investigate("infrastructure_investigator", ctx, plan, "q", prior=[])
    assert [t.status for t in ctx.records] == ["ok", "denied"]
    assert client.calls[0]["tools"] and "inspect_commit" not in client.calls[0]["tools"]  # least privilege in schema too
    assert [f.statement for f in rep.findings] == ["Redis p99 rose"]          # uncited observation dropped
    assert [h.category.value for h in rep.hypotheses] == ["redis_degradation"]  # uncited hypothesis dropped
    assert rep.hypotheses[0].supporting_evidence == ["ev-inf-001"]
    assert rep.hypotheses[0].trigger_time is not None  # derived from evidence, not model prose
    assert len(calls) == 4 and all(c.model == "scripted" for c in calls)


def test_invalid_structured_output_retries_then_succeeds(make_ctx):
    s = get_scenario("redis-deploy-distractor")
    plan = plan_heuristic(incident_from_scenario("t", s))
    ctx = make_ctx(agent="code_investigator", budget=2)
    client = ScriptedChatClient(chat_responses=[ChatResult(content="none")],
                                structured_responses=[ValueError("bad json"), {"summary": "ok", "findings": [], "hypotheses": []}])
    calls = []
    rep = LLMReasoner(client, calls.append).investigate("code_investigator", ctx, plan, "q", prior=[])
    assert rep.summary == "ok"
    assert [c.status for c in calls] == ["ok", "invalid_output", "ok"]


def test_llm_failure_falls_back_to_heuristic_end_to_end():
    """If the provider is down, the investigation still completes with deterministic reasoning, and errors are recorded."""
    class Broken(ScriptedChatClient):
        def chat(self, messages, tools=None):
            raise ConnectionError("provider unreachable")

        def structured(self, messages, schema):
            raise ConnectionError("provider unreachable")

    s = get_scenario("orders-deadlock")
    inc = incident_from_scenario("fb", s)
    g = build_graph("multi_agent_critic", include_approval=False, checkpointer=InMemorySaver())
    out = g.invoke({"incident": inc.model_dump(mode="json"), "architecture": "multi_agent_critic", "reasoner": "llm"},
                   {"configurable": {"thread_id": "fb"}}, context=make_context("fb", s, Settings(), client=Broken()))
    assert out["status"] == "completed"
    assert out["root_cause"]["category"] == "db_deadlock"
    assert any("LLM failed" in e for e in out["errors"])
    assert any(m["status"] == "error" for m in out["model_calls"])
