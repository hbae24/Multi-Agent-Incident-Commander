"""Integration tests: graph execution, parallel fan-out, checkpoint/resume, approval logic."""
import sqlite3

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from incident_commander.domain.models import Architecture
from incident_commander.graph.build import build_graph, graph_shape
from incident_commander.graph.state import Settings
from incident_commander.scenarios.catalog import get_scenario
from incident_commander.services.factory import incident_from_scenario, make_context


def _input(sid, arch):
    s = get_scenario(sid)
    return s, {"incident": incident_from_scenario("t-" + sid, s).model_dump(mode="json"), "architecture": arch, "reasoner": "heuristic"}


def test_graph_shapes_differ_by_architecture():
    single = graph_shape(Architecture.SINGLE_AGENT)
    multi = graph_shape(Architecture.MULTI_AGENT_CRITIC)
    assert "generalist" in single["nodes"] and "critic" not in single["nodes"]
    assert {"code_investigator", "telemetry_investigator", "infrastructure_investigator", "critic", "followup"} <= set(multi["nodes"])
    assert any(e["conditional"] for e in multi["edges"])


def test_specialists_run_in_parallel_and_merge_reports():
    s, inp = _input("redis-deploy-distractor", "multi_agent_critic")
    g = build_graph("multi_agent_critic", include_approval=False, checkpointer=InMemorySaver())
    out = g.invoke(inp, {"configurable": {"thread_id": "p"}}, context=make_context("p", s, Settings()))
    assert set(out["reports"]) == {"code_investigator", "telemetry_investigator", "infrastructure_investigator"}
    ids = [e["id"] for e in out["evidence"]]
    assert len(ids) == len(set(ids)), "evidence ids must be unique across parallel branches"
    assert out["status"] == "completed" and out["root_cause"]["category"] == "redis_degradation"
    assert out["critic_reports"] and out["critic_round"] <= 2


def test_checkpoint_pause_and_resume_across_graph_instances(tmp_path):
    s, inp = _input("payments-bad-env", "multi_agent_critic")
    db = str(tmp_path / "cp.db")
    cfg = {"configurable": {"thread_id": "resume-1"}}
    g1 = build_graph("multi_agent_critic", checkpointer=SqliteSaver(sqlite3.connect(db, check_same_thread=False)))
    list(g1.stream(inp, cfg, context=make_context("resume-1", s, Settings()), stream_mode="updates"))
    snap = g1.get_state(cfg)
    assert snap.next == ("approval",)
    actions = [i.value for t in snap.tasks for i in t.interrupts][0]["actions"]
    # simulate a server restart: brand new graph + connection
    g2 = build_graph("multi_agent_critic", checkpointer=SqliteSaver(sqlite3.connect(db, check_same_thread=False)))
    decision = {"decisions": [{"action_id": actions[0]["id"], "decision": "approve"}], "approver": "alice", "comment": "ok"}
    list(g2.stream(Command(resume=decision), cfg, context=make_context("resume-1", s, Settings()), stream_mode="updates"))
    final = g2.get_state(cfg).values
    assert final["status"] == "completed"
    assert final["approval"]["approver"] == "alice"
    executed = {r["action_id"] for r in final["action_results"] if r["status"] == "executed"}
    assert actions[0]["id"] in executed


def test_rejecting_everything_executes_nothing_gated():
    s, inp = _input("checkout-bad-deploy", "multi_agent_critic")
    g = build_graph("multi_agent_critic", checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "rej"}}
    ctx = make_context("rej", s, Settings())
    list(g.stream(inp, cfg, context=ctx))
    actions = [i.value for t in g.get_state(cfg).tasks for i in t.interrupts][0]["actions"]
    list(g.stream(Command(resume={"decisions": [{"action_id": a["id"], "decision": "reject"} for a in actions]}), cfg, context=ctx))
    final = g.get_state(cfg).values
    assert final["approval"]["status"] == "rejected"
    gated = {a["id"] for a in actions}
    assert all(r["status"] == "skipped" for r in final["action_results"] if r["action_id"] in gated)


def test_forged_approval_ids_are_ignored():
    s, inp = _input("checkout-bad-deploy", "multi_agent_critic")
    g = build_graph("multi_agent_critic", checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "forge"}}
    ctx = make_context("forge", s, Settings())
    list(g.stream(inp, cfg, context=ctx))
    list(g.stream(Command(resume={"decisions": [{"action_id": "act-999", "decision": "approve"}]}), cfg, context=ctx))
    assert g.get_state(cfg).values["approval"]["status"] == "rejected"


def test_single_agent_graph_runs():
    s, inp = _input("checkout-db-pool", "single_agent")
    g = build_graph("single_agent", include_approval=False, checkpointer=InMemorySaver())
    out = g.invoke(inp, {"configurable": {"thread_id": "s"}}, context=make_context("s", s, Settings()))
    assert out["plan"] and list(out["reports"]) == ["generalist"]
    assert len(out["tool_calls"]) <= Settings().budgets["generalist"]
