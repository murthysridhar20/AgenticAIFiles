"""Shared test helpers: load fixtures and run a single agent on a case."""

import json
from pathlib import Path
from typing import Any

from orchestrai.agents.base import Agent, build_task
from orchestrai.schemas import AgentResult, CaseInput, CaseView

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_case(case_id: str) -> CaseInput:
    """Load ``tests/fixtures/case_NNN.json`` for ``CASE-NNN``."""
    number = case_id.removeprefix("CASE-")
    data = json.loads((FIXTURES / f"case_{number}.json").read_text(encoding="utf-8"))
    return CaseInput.model_validate(data)


def view(case_id: str, **fault_overrides: Any) -> CaseView:
    """The CaseView of a fixture, optionally with some fault flags changed."""
    case_view = load_case(case_id).to_view()
    if fault_overrides:
        faults = case_view.faults.model_copy(update=fault_overrides)
        case_view = case_view.model_copy(update={"faults": faults})
    return case_view


def run_agent(
    agent: Agent, case_view: CaseView, context: dict[str, Any] | None = None
) -> AgentResult:
    """Run ``agent`` directly (no fault injection) on ``case_view``."""
    task = build_task(agent.capability, agent.capability, case_view)
    return agent.run(task, context or {})
