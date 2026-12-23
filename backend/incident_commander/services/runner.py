"""Runs investigations in background threads and resumes them after human approval.

Lifecycle: queued → investigating → awaiting_approval → executing → completed (or failed).
The LangGraph SQLite checkpointer persists state at every step, so an investigation that is
awaiting approval survives a server restart and can be resumed later.
"""
from __future__ import annotations

import sqlite3
import threading
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from ..config import AppConfig
from ..domain.models import Architecture, Incident
from ..providers.capture import TelemetryCapture
from ..graph.build import build_graph
from ..graph.state import EventSink, InvestigationContext, Settings
from ..llm.client import ChatClient, build_client_from_env
from ..scenarios.catalog import get_scenario
from .factory import incident_from_scenario, make_context, make_capture_context
from .store import Store

ACTIVE = {"queued", "investigating", "executing", "resuming"}


class StoreSink(EventSink):
    def __init__(self, store: Store):
        self.store = store

    def emit(self, investigation_id: str, kind: str, payload: dict[str, Any]) -> None:
        self.store.add_event(investigation_id, kind, payload)


class InvestigationManager:
    def __init__(self, config: AppConfig, store: Store, client: ChatClient | None = None):
        self.config, self.store = config, store
        self.sink = StoreSink(store)
        self.client = client if client is not None else build_client_from_env()
        conn = sqlite3.connect(str(config.checkpoint_path), check_same_thread=False)
        self.checkpointer = SqliteSaver(conn)
        self.graphs = {a: build_graph(a, include_approval=True, checkpointer=self.checkpointer) for a in Architecture}
        self.contexts: dict[str, InvestigationContext] = {}
        self.threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._recover()

    @property
    def reasoner(self) -> str:
        return "llm" if self.client else "heuristic"

    def _recover(self) -> None:
        """Runs that were mid-flight when the process died cannot be resumed mid-tool-call; mark them failed."""
        for inv in self.store.list_investigations(limit=1000):
            if inv["status"] in ACTIVE:
                self.store.update_investigation(inv["id"], status="failed", error="server restarted during investigation")

    def _settings(self) -> Settings:
        d = self.config.demo_delay_ms / 1000
        return Settings(delay_s=d, node_delay_s=d * 1.5, max_critic_rounds=self.config.max_critic_rounds, include_approval=True)

    def _ctx(self, inv_id: str, scenario_id: str) -> InvestigationContext:
        with self._lock:
            if inv_id not in self.contexts:
                if scenario_id.startswith("capture-"):
                    raw = self.store.get_capture(scenario_id)
                    if raw is None:
                        raise KeyError("investigation capture missing")
                    self.contexts[inv_id] = make_capture_context(inv_id, TelemetryCapture.model_validate_json(raw),
                                                               self._settings(), self.sink, self.client)
                else:
                    self.contexts[inv_id] = make_context(inv_id, get_scenario(scenario_id), self._settings(), self.sink, self.client)
            return self.contexts[inv_id]

    # ------------------------------------------------------------------ public API
    def start(self, scenario_id: str, architecture: str, description: str | None = None, title: str | None = None) -> str:
        scenario = get_scenario(scenario_id)
        arch = Architecture(architecture)
        inv_id = f"inv-{datetime.now(timezone.utc):%m%d%H%M%S}-{uuid.uuid4().hex[:4]}"
        inc = incident_from_scenario(inv_id, scenario, description, title)
        self.store.create_investigation(id=inv_id, scenario_id=scenario.id, architecture=arch.value, reasoner=self.reasoner,
                                        title=inc.title, description=inc.description, status="queued")
        self.sink.emit(inv_id, "investigation_created", {"incident": inc.model_dump(mode="json"), "architecture": arch.value,
                                                        "reasoner": self.reasoner})
        payload = {"incident": inc.model_dump(mode="json"), "architecture": arch.value, "reasoner": self.reasoner}
        self._spawn(inv_id, scenario.id, arch, payload, "investigating")
        return inv_id

    def start_capture(self, environment: dict, architecture: str, description: str, title: str | None = None) -> str:
        capture_id = environment["capture_id"]
        raw = self.store.get_capture(capture_id) if capture_id else None
        if raw is None:
            raise ValueError("upload a telemetry capture before starting an investigation")
        capture = TelemetryCapture.model_validate_json(raw)
        arch = Architecture(architecture)
        inv_id = f"inv-{datetime.now(timezone.utc):%m%d%H%M%S}-{uuid.uuid4().hex[:4]}"
        inc = Incident(id=inv_id, title=title or environment["name"], description=description,
                       reported_at=capture.reported_at, scenario_id=capture_id)
        self.store.create_investigation(id=inv_id, scenario_id=capture_id, architecture=arch.value,
                                        reasoner=self.reasoner, title=inc.title, description=inc.description, status="queued")
        payload = {"incident": inc.model_dump(mode="json"), "architecture": arch.value, "reasoner": self.reasoner}
        self.sink.emit(inv_id, "investigation_created", payload)
        self._spawn(inv_id, capture_id, arch, payload, "investigating")
        return inv_id

    def approve(self, inv_id: str, decision: dict) -> None:
        inv = self.store.get_investigation(inv_id)
        if not inv:
            raise KeyError(inv_id)
        if inv["status"] != "awaiting_approval":
            raise ValueError(f"investigation is {inv['status']}, not awaiting approval")
        self.sink.emit(inv_id, "approval_submitted", decision)
        self._spawn(inv_id, inv["scenario_id"], Architecture(inv["architecture"]), Command(resume=decision), "executing")

    def config_for(self, inv_id: str) -> dict:
        return {"configurable": {"thread_id": inv_id}, "recursion_limit": 60}

    def state(self, inv_id: str) -> tuple[dict, tuple, list]:
        inv = self.store.get_investigation(inv_id)
        if not inv:
            raise KeyError(inv_id)
        snap = self.graphs[Architecture(inv["architecture"])].get_state(self.config_for(inv_id))
        interrupts = [i.value for t in snap.tasks for i in getattr(t, "interrupts", ())]
        return dict(snap.values or {}), tuple(snap.next or ()), interrupts

    # ------------------------------------------------------------------ execution
    def _spawn(self, inv_id: str, scenario_id: str, arch: Architecture, payload: Any, status: str) -> None:
        self.store.update_investigation(inv_id, status=status)
        t = threading.Thread(target=self._run, args=(inv_id, scenario_id, arch, payload), daemon=True, name=f"run-{inv_id}")
        self.threads[inv_id] = t
        t.start()

    def _run(self, inv_id: str, scenario_id: str, arch: Architecture, payload: Any) -> None:
        graph = self.graphs[arch]
        cfg = self.config_for(inv_id)
        try:
            ctx = self._ctx(inv_id, scenario_id)
            for _ in graph.stream(payload, cfg, context=ctx, stream_mode="updates"):
                pass
            snap = graph.get_state(cfg)
            interrupts = [i.value for t in snap.tasks for i in getattr(t, "interrupts", ())]
            values = snap.values or {}
            rc = values.get("root_cause") or {}
            if interrupts:
                self.store.update_investigation(inv_id, status="awaiting_approval", root_cause=rc.get("category"), confidence=rc.get("confidence"))
                self.sink.emit(inv_id, "awaiting_approval", interrupts[0])
            else:
                self.store.update_investigation(inv_id, status="completed", root_cause=rc.get("category"), confidence=rc.get("confidence"))
                self.sink.emit(inv_id, "investigation_completed", {"root_cause": rc.get("category"), "confidence": rc.get("confidence")})
        except Exception as e:
            self.store.update_investigation(inv_id, status="failed", error=f"{type(e).__name__}: {e}")
            self.sink.emit(inv_id, "investigation_failed", {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]})

    def wait(self, inv_id: str, timeout: float = 60) -> None:
        t = self.threads.get(inv_id)
        if t:
            t.join(timeout)

