"""Agent protocol, Task model and AgentRegistry.

Conventions shared by every agent:

- ``task.inputs`` carries the **case data** the capability needs (built by :func:`select_inputs`
  from a ``CaseView``; never ``ground_truth``, never ``faults``).
- ``context`` carries the **outputs of earlier steps** (for example ``ocr_fields`` or ``checks``),
  keyed as in ``docs/schemas.md`` section 4.3. For the Sequential baseline this is its flat dict.
- An agent returns an ``AgentResult`` and never raises for an expected failure.
- Agents report ``simulated_latency_ms = 0``; the FaultInjector assigns the simulated latency.
"""

from collections.abc import Mapping
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ValidationError

from orchestrai.schemas import AgentResult, Capability, CaseView, ErrorCode, ExecStatus, Task

__all__ = [
    "Agent", "AgentRegistry", "Context", "Task", "build_task", "failure", "read_model",
    "select_inputs", "success",
]

Context = Mapping[str, Any]
M = TypeVar("M", bound=BaseModel)


@runtime_checkable
class Agent(Protocol):
    """A specialist that does one job and reports what it found."""

    agent_id: str
    capability: Capability

    def run(self, task: Task, context: Context) -> AgentResult:
        """Run the task. Expected failures come back as a non-success status, never raised."""
        ...


def check_task(agent: Agent, task: Task) -> None:
    """Refuse a task meant for another capability (a wiring bug, so it raises)."""
    if task.capability != agent.capability:
        raise ValueError(f"{agent.agent_id} ({agent.capability}) got a {task.capability} task")


def success(agent: Agent, output: BaseModel, *, confidence: float | None = None) -> AgentResult:
    """A successful run; ``output`` is a validated output model, stored as plain JSON data."""
    return AgentResult(
        agent_id=agent.agent_id,
        capability=agent.capability,
        status=ExecStatus.SUCCESS,
        output=output.model_dump(mode="json"),
        confidence=confidence,
    )


def failure(agent: Agent, status: ExecStatus, code: ErrorCode, detail: str) -> AgentResult:
    """A run that did not succeed, with an empty output."""
    return AgentResult(
        agent_id=agent.agent_id,
        capability=agent.capability,
        status=status,
        error_code=code,
        detail=detail,
    )


def read_model(source: Mapping[str, Any], key: str, model: type[M]) -> M | None:
    """Return ``source[key]`` validated as ``model``; None if it is absent, null or invalid."""
    value = source.get(key)
    if value is None:
        return None
    try:
        return model.model_validate(value)
    except ValidationError:
        return None


class AgentRegistry:
    """Agents grouped by capability: one primary first, then alternates in registration order."""

    def __init__(self) -> None:
        self._by_capability: dict[Capability, list[Agent]] = {}
        self._by_id: dict[str, Agent] = {}

    def register(self, agent: Agent, *, primary: bool = False) -> None:
        """Add ``agent``; ``primary=True`` puts it first for its capability."""
        if agent.agent_id in self._by_id:
            raise ValueError(f"agent id already registered: {agent.agent_id}")
        self._by_id[agent.agent_id] = agent
        agents = self._by_capability.setdefault(Capability(agent.capability), [])
        if primary:
            agents.insert(0, agent)
        else:
            agents.append(agent)

    def agents_for(self, capability: Capability) -> list[Agent]:
        """All agents for ``capability``, primary first (empty list if none)."""
        return list(self._by_capability.get(capability, []))

    def primary(self, capability: Capability) -> Agent:
        """The primary agent for ``capability``."""
        agents = self.agents_for(capability)
        if not agents:
            raise KeyError(f"no agent registered for capability {capability}")
        return agents[0]

    def alternates(self, capability: Capability) -> list[Agent]:
        """Every non-primary agent for ``capability``, in order of preference."""
        return self.agents_for(capability)[1:]

    def get(self, agent_id: str) -> Agent:
        """Look an agent up by id."""
        return self._by_id[agent_id]

    def capabilities(self) -> list[Capability]:
        """Capabilities that have at least one agent."""
        return list(self._by_capability)


def select_inputs(capability: Capability, case_view: CaseView) -> dict[str, Any]:
    """Pick the case data a capability needs. Upstream outputs travel in the run context.

    Only a ``CaseView`` is accepted, so ground truth can never reach an agent.
    """
    if not isinstance(case_view, CaseView):
        raise TypeError(f"agents receive a CaseView, not {type(case_view).__name__}")
    match capability:
        case Capability.OCR:
            return {"document": case_view.document}
        case Capability.VALIDATION:
            return {"applicant_declared": case_view.applicant_declared}
        case Capability.RETRIEVAL:
            return {
                "document_type": case_view.document_type,
                "jurisdiction": case_view.jurisdiction,
            }
        case Capability.KYC:
            return {"registry_record": case_view.registry_record}
        case Capability.RISK:
            return {
                "jurisdiction": case_view.jurisdiction,
                "ocr_quality": case_view.document.ocr_quality,
            }
        case Capability.SYNTHESIS:
            return {"case_id": case_view.case_id}
        case Capability.TRANSLATION:
            return {"report_language": case_view.report_language}
    raise ValueError(f"unknown capability: {capability}")


def build_task(
    task_id: str,
    capability: Capability,
    case_view: CaseView,
    *,
    depends_on: list[str] | None = None,
    max_attempts: int = 1,
) -> Task:
    """Create a Task whose inputs are selected from ``case_view`` for ``capability``."""
    return Task(
        task_id=task_id,
        capability=capability,
        inputs=select_inputs(capability, case_view),
        depends_on=depends_on or [],
        max_attempts=max_attempts,
    )
