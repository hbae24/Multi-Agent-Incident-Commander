"""Benchmark harness: run scenarios × architectures, score against hidden ground truth.

Every number this produces comes from an actual run. Nothing is estimated or filled in.
"""
from __future__ import annotations

import statistics
import time
import uuid
from collections import defaultdict
from typing import Any, Callable

from langgraph.checkpoint.memory import InMemorySaver

from ..domain.models import Architecture, Evidence, RootCause
from ..domain.taxonomy import RootCauseCategory as C
from ..graph.build import build_graph
from ..graph.state import Settings
from ..llm.client import ChatClient
from ..scenarios.builder import Scenario
from ..scenarios.catalog import list_scenarios
from ..services.factory import incident_from_scenario, make_context

CONFIDENT = 0.7


def score_run(s: Scenario, state: dict) -> dict[str, Any]:
    gt = s.ground_truth
    accepted = {gt.category.value, *(c.value for c in gt.also_accept)}
    rc = RootCause.model_validate(state["root_cause"])
    ev = {e["id"]: Evidence.model_validate(e) for e in state.get("evidence", [])}
    hyps = {h["id"]: h for h in state.get("hypotheses", [])}
    ranked_cats = [hyps[h]["category"] for h in rc.ranked_hypotheses if h in hyps]
    if rc.category == C.NO_FAULT_FOUND:
        ranked_cats = [C.NO_FAULT_FOUND.value] + ranked_cats
    correct = rc.category.value in accepted
    top3 = any(c in accepted for c in list(dict.fromkeys(ranked_cats))[:3])
    service_ok = rc.affected_service in gt.affected_services
    cited = set(rc.supporting_evidence) | {i for l in rc.causal_chain for i in l.evidence_ids}
    valid = [i for i in cited if i in ev]
    cited_signals = {f"{ev[i].service}:{ev[i].signal}" for i in valid}
    key = set(gt.key_signals)
    support = None if not key else len(key & cited_signals) / len(key)
    tc = state.get("tool_calls", [])
    mc = state.get("model_calls", [])
    costs = [m.get("cost_usd") for m in mc]
    return {
        "scenario_id": s.id, "difficulty": s.difficulty, "truth": gt.category.value, "accepted": sorted(accepted),
        "truth_services": gt.affected_services, "predicted": rc.category.value, "predicted_service": rc.affected_service,
        "confidence": rc.confidence, "correct": correct, "top3": top3, "service_correct": service_ok,
        "confident_wrong": (not correct) and rc.confidence >= CONFIDENT,
        "evidence_key_signal_recall": support, "evidence_cited": len(cited), "evidence_citations_valid": len(valid) / len(cited) if cited else 1.0,
        "tool_calls": len(tc), "tool_errors": sum(1 for t in tc if t["status"] in ("error", "partial")),
        "model_calls": len(mc), "input_tokens": sum(m.get("input_tokens", 0) for m in mc),
        "output_tokens": sum(m.get("output_tokens", 0) for m in mc),
        "cost_usd": sum(costs) if mc and all(c is not None for c in costs) else None,  # None = unknown / not applicable
        "critic_rounds": int(state.get("critic_round") or 0), "hypotheses": len(state.get("hypotheses", [])),
        "ranked": list(dict.fromkeys(ranked_cats))[:5], "errors": state.get("errors", [])[:5],
    }


def calibration(rows: list[dict], bins: int = 5) -> dict[str, Any]:
    if not rows:
        return {"brier": None, "ece": None, "bins": []}
    brier = statistics.mean((r["confidence"] - (1.0 if r["correct"] else 0.0)) ** 2 for r in rows)
    out, ece = [], 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [r for r in rows if lo <= r["confidence"] < hi or (b == bins - 1 and r["confidence"] == 1.0)]
        if not sel:
            out.append({"range": [lo, hi], "n": 0, "confidence": None, "accuracy": None})
            continue
        conf = statistics.mean(r["confidence"] for r in sel)
        acc = statistics.mean(1.0 if r["correct"] else 0.0 for r in sel)
        ece += len(sel) / len(rows) * abs(conf - acc)
        out.append({"range": [lo, hi], "n": len(sel), "confidence": round(conf, 3), "accuracy": round(acc, 3)})
    return {"brier": round(brier, 4), "ece": round(ece, 4), "bins": out}


def summarize(rows: list[dict]) -> dict[str, Any]:
    def mean(key):
        vals = [r[key] for r in rows if r[key] is not None]
        return round(statistics.mean(vals), 4) if vals else None
    costs = [r["cost_usd"] for r in rows]
    by_cat: dict[str, list] = defaultdict(list)
    for r in rows:
        by_cat[r["truth"]].append(r["correct"])
    return {
        "runs": len(rows), "root_cause_accuracy": mean("correct"), "top3_accuracy": mean("top3"),
        "affected_service_accuracy": mean("service_correct"), "false_positive_rate": mean("confident_wrong"),
        "avg_duration_ms": mean("duration_ms"), "avg_tool_calls": mean("tool_calls"), "avg_model_calls": mean("model_calls"),
        "avg_input_tokens": mean("input_tokens"), "avg_output_tokens": mean("output_tokens"),
        "avg_cost_usd": round(statistics.mean(costs), 6) if costs and all(c is not None for c in costs) else None,
        "evidence_key_signal_recall": mean("evidence_key_signal_recall"), "evidence_citations_valid": mean("evidence_citations_valid"),
        "avg_confidence": mean("confidence"), "calibration": calibration(rows),
        "accuracy_by_category": {k: round(sum(v) / len(v), 3) for k, v in sorted(by_cat.items())},
    }


def run_benchmark(architectures: list[str], scenario_ids: list[str] | None = None, client: ChatClient | None = None,
                  repeats: int = 1, progress: Callable[[float, dict], None] | None = None) -> dict[str, Any]:
    scenarios = [s for s in list_scenarios() if not scenario_ids or s.id in scenario_ids]
    total = len(scenarios) * len(architectures) * repeats
    rows: list[dict] = []
    done = 0
    for arch in architectures:
        graph = build_graph(Architecture(arch), include_approval=False, checkpointer=InMemorySaver())
        for rep in range(repeats):
            for s in scenarios:
                run_id = f"eval-{uuid.uuid4().hex[:8]}"
                ctx = make_context(run_id, s, Settings(), client=client)
                inc = incident_from_scenario(run_id, s)
                t0 = time.perf_counter()
                try:
                    state = graph.invoke({"incident": inc.model_dump(mode="json"), "architecture": arch,
                                          "reasoner": "llm" if client else "heuristic"},
                                         {"configurable": {"thread_id": run_id}, "recursion_limit": 60}, context=ctx)
                    row = score_run(s, state)
                except Exception as e:  # a crashed run is a failed run, not a skipped one
                    row = {"scenario_id": s.id, "difficulty": s.difficulty, "truth": s.ground_truth.category.value, "accepted": [],
                           "truth_services": s.ground_truth.affected_services, "predicted": "error", "predicted_service": "",
                           "confidence": 0.0, "correct": False, "top3": False, "service_correct": False, "confident_wrong": False,
                           "evidence_key_signal_recall": 0.0 if s.ground_truth.key_signals else None, "evidence_cited": 0,
                           "evidence_citations_valid": None, "tool_calls": 0, "tool_errors": 0, "model_calls": 0, "input_tokens": 0,
                           "output_tokens": 0, "cost_usd": None, "critic_rounds": 0, "hypotheses": 0, "ranked": [],
                           "errors": [f"{type(e).__name__}: {e}"]}
                row.update(architecture=arch, repeat=rep, duration_ms=int((time.perf_counter() - t0) * 1000))
                rows.append(row)
                done += 1
                if progress:
                    progress(done / total, row)
    summary = {a: summarize([r for r in rows if r["architecture"] == a]) for a in architectures}
    return {"reasoner": "llm:" + client.model_name if client else "heuristic", "architectures": architectures,
            "scenarios": [s.id for s in scenarios], "repeats": repeats, "summary": summary, "runs": rows}


def to_markdown(result: dict) -> str:
    L = [f"Reasoner: `{result['reasoner']}` · scenarios: {len(result['scenarios'])} · repeats: {result['repeats']}", "",
         "| Architecture | Root-cause acc. | Top-3 acc. | Service acc. | Confident-wrong rate | Avg tool calls | Avg model calls | Brier | ECE |",
         "|---|---|---|---|---|---|---|---|---|"]
    for a, s in result["summary"].items():
        cal = s["calibration"]
        L.append(f"| {a} | {s['root_cause_accuracy']:.0%} | {s['top3_accuracy']:.0%} | {s['affected_service_accuracy']:.0%} | "
                 f"{s['false_positive_rate']:.0%} | {s['avg_tool_calls']:.1f} | {s['avg_model_calls']:.1f} | {cal['brier']} | {cal['ece']} |")
    L += ["", "Misses:", ""]
    for r in result["runs"]:
        if not r["correct"]:
            L.append(f"- `{r['architecture']}` on `{r['scenario_id']}`: predicted **{r['predicted']}** on {r['predicted_service']} "
                     f"(truth {r['truth']}, confidence {r['confidence']:.2f})")
    return "\n".join(L)
