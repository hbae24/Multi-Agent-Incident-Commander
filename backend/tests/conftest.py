import pytest

from incident_commander.domain.models import InvestigationPlan
from incident_commander.agents.heuristic import plan_heuristic
from incident_commander.scenarios.catalog import get_scenario
from incident_commander.services.factory import incident_from_scenario
from incident_commander.providers.synthetic import synthetic_providers
from incident_commander.tools.catalog import REGISTRY, TOOLSETS
from incident_commander.tools.runtime import FaultState, IdAllocator, ToolContext


@pytest.fixture
def scenario():
    return get_scenario("redis-deploy-distractor")


@pytest.fixture
def make_ctx():
    def _make(scenario_id="redis-deploy-distractor", agent="telemetry_investigator", budget=10, faults=None):
        s = get_scenario(scenario_id)
        plan: InvestigationPlan = plan_heuristic(incident_from_scenario("t", s))
        return ToolContext(agent=agent, allowed=TOOLSETS[agent], budget=budget, registry=REGISTRY, providers=synthetic_providers(s),
                           window_start=plan.window_start, window_end=plan.window_end,
                           faults=FaultState(s.tool_faults if faults is None else faults), ids=IdAllocator())
    return _make
