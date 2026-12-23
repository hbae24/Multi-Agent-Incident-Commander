"""Wiring: build the runtime context for one investigation."""
from __future__ import annotations

from datetime import timedelta

from ..domain.models import Incident
from ..graph.state import EventSink, InvestigationContext, Settings
from ..llm.client import ChatClient
from ..providers.synthetic import synthetic_providers
from ..scenarios.builder import Scenario
from ..tools.runtime import FaultState, IdAllocator


def incident_from_scenario(inv_id: str, scenario: Scenario, description: str | None = None, title: str | None = None) -> Incident:
    return Incident(id=inv_id, title=title or scenario.title, description=description or scenario.prompt,
                    reported_at=scenario.reported_at, severity=scenario.severity, scenario_id=scenario.id)


def make_context(inv_id: str, scenario: Scenario, settings: Settings, sink: EventSink | None = None,
                 client: ChatClient | None = None) -> InvestigationContext:
    return InvestigationContext(investigation_id=inv_id, scenario=scenario, providers=synthetic_providers(scenario),
                                settings=settings, sink=sink or EventSink(), faults=FaultState(scenario.tool_faults),
                                ids=IdAllocator(), client=client)


def window_minutes(scenario: Scenario) -> int:
    return int((scenario.reported_at - scenario.window_start) / timedelta(minutes=1))



def make_capture_context(inv_id, capture, settings, sink=None, client=None):
    from ..providers.capture import captured_providers
    return InvestigationContext(investigation_id=inv_id, scenario=capture, providers=captured_providers(capture),
                                settings=settings, sink=sink or EventSink(), faults=FaultState({}),
                                ids=IdAllocator(), client=client)
