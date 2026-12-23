"""HTTP API (FastAPI). Run with:  uvicorn incident_commander.api.app:create_app --factory --reload"""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator, field_validator

from ..providers.capture import TelemetryCapture

from ..config import AppConfig, load_dotenv
from ..domain.models import Architecture
from ..domain.taxonomy import HUMAN_LABEL, RootCauseCategory
from ..evals.benchmark import run_benchmark
from ..graph.build import graph_shape
from ..scenarios.catalog import get_scenario, list_scenarios
from ..services.runner import InvestigationManager
from ..services.store import Store
from ..tools.catalog import REGISTRY, TOOLSETS

TERMINAL = {"completed", "failed", "awaiting_approval"}


class StartRequest(BaseModel):
    scenario_id: str | None = None
    environment_id: str | None = None
    architecture: Architecture = Architecture.MULTI_AGENT_CRITIC
    description: str | None = Field(None, max_length=2000)
    title: str | None = Field(None, max_length=200)


    @model_validator(mode="after")
    def one_source(self):
        if bool(self.scenario_id) == bool(self.environment_id):
            raise ValueError("select exactly one scenario or environment")
        if self.environment_id and not (self.description or "").strip():
            raise ValueError("describe the observed incident")
        return self


class EnvironmentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("name must not be blank")
        return value.strip()


class Decision(BaseModel):
    action_id: str
    decision: Literal["approve", "reject"]


class ApprovalRequest(BaseModel):
    decisions: list[Decision]
    approver: str = Field("on-call engineer", max_length=100)
    comment: str | None = Field(None, max_length=1000)


class EvalRequest(BaseModel):
    architectures: list[Architecture] = list(Architecture)
    scenario_ids: list[str] | None = None
    repeats: int = Field(1, ge=1, le=5)


def node_status_from_events(events: list[dict]) -> dict[str, str]:
    st: dict[str, str] = {}
    for e in events:
        node = e["payload"].get("node") if isinstance(e["payload"], dict) else None
        if not node:
            continue
        st[node] = {"node_started": "running", "node_completed": "completed", "node_failed": "failed",
                    "node_interrupted": "interrupted"}.get(e["kind"], st.get(node, "waiting"))
    return st


def create_app(config: AppConfig | None = None, manager: InvestigationManager | None = None) -> FastAPI:
    if config is None:
        load_dotenv()
        config = AppConfig()
    store = Store(config.db_path)
    mgr = manager or InvestigationManager(config, store)
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Seed one baseline run so the dashboard is never empty — heuristic only (free and deterministic).
        if mgr.client is None and not store.list_evals():
            start_eval(EvalRequest())
        yield

    app = FastAPI(title="AI Incident Commander", version="1.0.0", lifespan=lifespan,
                  description="Multi-agent incident investigation with evidence provenance, a critic, human approval and evals.")
    app.add_middleware(CORSMiddleware, allow_origins=config.cors_origins, allow_methods=["*"], allow_headers=["*"])
    app.state.manager, app.state.store = mgr, store
    shapes = {a.value: graph_shape(a) for a in Architecture}

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health():
        return {"status": "ok", "reasoner": mgr.reasoner, "model": mgr.client.model_name if mgr.client else None,
                "langsmith": config.langsmith_enabled, "demo_delay_ms": config.demo_delay_ms}

    @app.get("/api/scenarios")
    def scenarios():
        return [s.public_summary() for s in list_scenarios()]

    @app.get("/api/graph")
    def graph(architecture: Architecture = Architecture.MULTI_AGENT_CRITIC):
        return shapes[architecture.value]

    @app.get("/api/tools")
    def tools():
        return {"tools": [{"name": s.name, "description": s.description, "group": s.group,
                           "args": s.args_model.model_json_schema()} for s in REGISTRY.values()],
                "toolsets": {k: sorted(v) for k, v in TOOLSETS.items()}}

    @app.get("/api/taxonomy")
    def taxonomy():
        return [{"category": c.value, "label": HUMAN_LABEL[c]} for c in RootCauseCategory]

    # ------------------------------------------------------------------ captured environments
    @app.get("/api/environments")
    def environments():
        return store.list_environments()

    @app.post("/api/environments", status_code=201)
    def create_environment(req: EnvironmentRequest):
        env_id = f"env-{uuid.uuid4().hex}"
        store.create_environment(env_id, req.name)
        return store.get_environment(env_id)

    @app.patch("/api/environments/{env_id}")
    def rename_environment(env_id: str, req: EnvironmentRequest):
        if not store.rename_environment(env_id, req.name):
            raise HTTPException(404, "environment not found")
        return store.get_environment(env_id)

    @app.delete("/api/environments/{env_id}", status_code=204)
    def delete_environment(env_id: str):
        if not store.delete_environment(env_id):
            raise HTTPException(404, "environment not found")

    @app.post("/api/environments/{env_id}/capture", status_code=201)
    def upload_capture(env_id: str, capture: TelemetryCapture):
        data = capture.model_dump_json()
        if len(data.encode()) > 4_000_000:
            raise HTTPException(413, "capture exceeds 4 MB")
        if not store.save_capture(env_id, f"capture-{uuid.uuid4().hex}", data):
            raise HTTPException(404, "environment not found")
        return store.get_environment(env_id)

    # ------------------------------------------------------------------ investigations
    @app.post("/api/investigations", status_code=201)
    def start(req: StartRequest):
        if req.environment_id:
            env = store.get_environment(req.environment_id)
            if not env:
                raise HTTPException(404, "environment not found")
            try:
                inv_id = mgr.start_capture(env, req.architecture.value, req.description.strip(), req.title)
            except ValueError as exc:
                raise HTTPException(409, str(exc))
            return {"id": inv_id}
        try:
            get_scenario(req.scenario_id)
        except KeyError:
            raise HTTPException(404, f"unknown scenario {req.scenario_id}")
        inv_id = mgr.start(req.scenario_id, req.architecture.value, req.description, req.title)
        return {"id": inv_id}

    @app.get("/api/investigations")
    def list_investigations(limit: int = Query(100, le=500)):
        return store.list_investigations(limit)

    @app.get("/api/investigations/{inv_id}")
    def snapshot(inv_id: str):
        meta = store.get_investigation(inv_id)
        if not meta:
            raise HTTPException(404, "investigation not found")
        values, nxt, interrupts = mgr.state(inv_id)
        events = store.events_after(inv_id, 0, limit=100_000)
        status = node_status_from_events(events)
        for n in nxt:
            if status.get(n) not in ("running", "interrupted"):
                status[n] = "interrupted" if interrupts else "running"
        out: dict[str, Any] = {"meta": meta, **values, "graph": shapes[meta["architecture"]], "node_status": status,
                               "pending_approval": interrupts[0] if interrupts and meta["status"] == "awaiting_approval" else None,
                               "last_event_seq": events[-1]["seq"] if events else 0}
        out["source"] = "capture" if meta["scenario_id"].startswith("capture-") else "simulated"
        if values.get("root_cause") and out["source"] == "simulated":
            gt = get_scenario(meta["scenario_id"]).ground_truth
            out["answer_key"] = {"category": gt.category.value, "label": HUMAN_LABEL[gt.category], "affected_services": gt.affected_services,
                                 "also_accept": [c.value for c in gt.also_accept], "explanation": gt.explanation, "distractors": gt.distractors}
        return out

    @app.get("/api/investigations/{inv_id}/events")
    def events(inv_id: str, after: int = 0):
        if not store.get_investigation(inv_id):
            raise HTTPException(404, "investigation not found")
        return store.events_after(inv_id, after, limit=2000)

    @app.get("/api/investigations/{inv_id}/stream")
    async def stream(inv_id: str, request: Request, after: int = 0):
        if not store.get_investigation(inv_id):
            raise HTTPException(404, "investigation not found")
        last = int(request.headers.get("last-event-id") or after)

        async def gen():
            nonlocal last
            idle = 0
            yield "retry: 2000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                batch = await asyncio.to_thread(store.events_after, inv_id, last, 500)
                for e in batch:
                    last = e["seq"]
                    yield f"id: {e['seq']}\nevent: {e['kind']}\ndata: {json.dumps(e)}\n\n"
                inv = await asyncio.to_thread(store.get_investigation, inv_id)
                idle = 0 if batch else idle + 1
                if inv and inv["status"] in TERMINAL and not batch and idle > 4:
                    yield f"event: end\ndata: {json.dumps({'status': inv['status']})}\n\n"
                    break
                if idle and idle % 40 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/investigations/{inv_id}/approval")
    def approve(inv_id: str, req: ApprovalRequest):
        try:
            mgr.approve(inv_id, req.model_dump())
        except KeyError:
            raise HTTPException(404, "investigation not found")
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"status": "executing"}

    @app.get("/api/investigations/{inv_id}/report.md", response_class=PlainTextResponse)
    def report_md(inv_id: str):
        if not store.get_investigation(inv_id):
            raise HTTPException(404, "investigation not found")
        values, _, _ = mgr.state(inv_id)
        if not values.get("report_markdown"):
            raise HTTPException(409, "report not ready")
        return values["report_markdown"]

    @app.delete("/api/investigations/{inv_id}", status_code=204)
    def delete(inv_id: str):
        meta = store.get_investigation(inv_id)
        if not meta:
            raise HTTPException(404, "investigation not found")
        if meta["status"] in ("queued", "investigating", "executing"):
            raise HTTPException(409, "cannot delete a running investigation")
        store.delete_investigation(inv_id)

    # ------------------------------------------------------------------ evals
    def _run_eval(run_id: str, req: EvalRequest):
        try:
            res = run_benchmark([a.value for a in req.architectures], req.scenario_ids, mgr.client, req.repeats,
                                lambda frac, row: store.update_eval(run_id, progress=round(frac, 3)))
            store.update_eval(run_id, status="completed", progress=1.0, results=res)
        except Exception as e:
            store.update_eval(run_id, status="failed", error=f"{type(e).__name__}: {e}")

    @app.post("/api/evals", status_code=201)
    def start_eval(req: EvalRequest):
        run_id = f"eval-{uuid.uuid4().hex[:8]}"
        store.create_eval(run_id, {**req.model_dump(mode="json"), "reasoner": mgr.reasoner,
                                   "model": mgr.client.model_name if mgr.client else None})
        threading.Thread(target=_run_eval, args=(run_id, req), daemon=True).start()
        return {"id": run_id}

    @app.get("/api/evals")
    def list_evals():
        return store.list_evals()

    @app.get("/api/evals/{run_id}")
    def get_eval(run_id: str):
        r = store.get_eval(run_id)
        if not r:
            raise HTTPException(404, "eval run not found")
        return r

    return app

