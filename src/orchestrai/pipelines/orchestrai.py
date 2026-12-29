"""OrchestrAI: dynamic task graph with shared state and three-tier recovery, on LangGraph.

The run is a cyclic LangGraph graph (docs/pseudocode.md section 5)::

    analyse_context -> plan_tasks -> dispatch -> monitor -+-> recover -+-> dispatch (loop)
                                        ^                 |            |
                                        +-----------------+            +-> finalise
                                                          +-> finalise

- ``plan_tasks`` decomposes the request into tasks with dependencies, not a fixed step list.
- ``dispatch`` runs every task whose dependencies are met, choosing the agent by capability.
- ``monitor`` inspects every result: execution status, output schema and business signals.
- ``recover`` is the recovery manager. Tier 1 = another agent, another query or one bounded
  retry; Tier 2 = the approved substitute service; Tier 3 = change the plan: escalate to human
  review, stop and request evidence, or safe stop.
- All shared data lives in one versioned ``AgentState``; agents read a view derived from it.

What stays the same as in the baselines: the agents, the fault injector, the fixtures and the
decision itself, which still comes from ``rules.decide_final_status`` through the synthesis
agent. The orchestrator may only make an outcome *more* cautious (an escalation), never less.
Every loop is bounded by ``config`` (attempts per task, recovery steps, graph steps).
"""

import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from orchestrai import config as settings  # ``config`` is LangGraph's node parameter name
from orchestrai import rules
from orchestrai.agents import build_default_registry
from orchestrai.agents.base import AgentRegistry, select_inputs
from orchestrai.agents.retrieval import ALTERNATE_QUERIES
from orchestrai.agents.synthesis import DISCLAIMER, summarise
from orchestrai.audit import AuditLogger, summarize
from orchestrai.clock import Clock, now
from orchestrai.faults import inject
from orchestrai.schemas import (
    OUTPUT_MODELS,
    AgentResult,
    AgentState,
    AuditEventType,
    AuditSummary,
    Capability,
    CaseView,
    CheckResult,
    CheckSummary,
    ErrorCode,
    EvidenceStatus,
    ExecStatus,
    FinalResult,
    FinalReview,
    FinalStatus,
    KycOutput,
    OcrFields,
    OcrOutput,
    OcrSummary,
    PipelineName,
    RecoveryAction,
    RetrievalOutput,
    RiskOutput,
    RiskState,
    StateError,
    Task,
    TaskState,
    ValidationOutput,
    VerificationState,
    VerificationSummary,
    VerifyResult,
)

OCR, CROSSCHECK, VALIDATION, RETRIEVAL = "ocr", "ocr_crosscheck", "validation", "retrieval"
KYC, RISK, SYNTHESIS, REVIEW_POLICY = "kyc", "risk", "synthesis", "review_policy"

# Capabilities whose alternate agent is an *approved substitute service* (Tier 2). For every
# other capability an alternate is simply another agent (Tier 1).
SUBSTITUTABLE_SERVICES: frozenset[Capability] = frozenset({Capability.KYC})
# Failures worth one more try on the same agent when there is no alternate.
RETRYABLE: frozenset[ErrorCode] = frozenset(
    {ErrorCode.TIMEOUT, ErrorCode.MALFORMED_OUTPUT, ErrorCode.HTTP_503})
# Evidence a reviewer needs once a case is escalated (finds POLICY-REVIEW-04).
REVIEW_POLICY_QUERY: str = "human review mandatory"

_SETTLED = frozenset({TaskState.DONE, TaskState.FAILED, TaskState.SKIPPED})
_SUSPICIOUS_VERIFICATION = frozenset(
    {VerifyResult.MISMATCH, VerifyResult.NOT_FOUND, VerifyResult.INCONCLUSIVE})

VerdictKind = Literal[
    "exec_failure", "no_evidence", "missing_fields", "incomplete_extraction", "conflict",
    "suspicious",
]


@dataclass
class PlannedTask:
    """One node of the task graph, with its current assignment."""

    task_id: str
    capability: Capability
    needs_done: tuple[str, ...] = ()  # these must have succeeded
    needs_settled: tuple[str, ...] = ()  # these must have finished, whatever the outcome
    required: bool = True  # False: failure is disclosed but does not block the case
    agent_id: str | None = None  # None = the primary agent for the capability
    query: str | None = None  # retrieval only: overrides the default query
    attempt: int = 0
    tried: list[str] = field(default_factory=list)


@dataclass
class Outcome:
    """One agent call awaiting the monitor."""

    task_id: str
    agent_id: str
    attempt: int
    result: AgentResult


@dataclass
class Verdict:
    """A monitor finding that the recovery manager must act on."""

    kind: VerdictKind
    task_id: str
    agent_id: str
    code: ErrorCode | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class GraphState(TypedDict):
    """What flows along the LangGraph edges."""

    state: AgentState
    plan: dict[str, PlannedTask]
    outcomes: list[Outcome]
    verdicts: list[Verdict]


@dataclass
class _Run:
    """Per-run services and counters, passed to the nodes through the LangGraph config."""

    case_view: CaseView
    run_idx: int
    log: AuditLogger
    calls: int = 0
    sim_ms: int = 0
    recovery_steps: int = 0  # Tier 1/2 actions that cause another agent call
    ocr: AgentResult | None = None
    synthesis: dict[str, Any] | None = None  # the accepted synthesis output
    decision: rules.Decision | None = None
    summary: str | None = None
    wall_start: float = field(default_factory=time.perf_counter)

    def wall_ms(self) -> float:
        return round((time.perf_counter() - self.wall_start) * 1000, 3)


def _run_of(config: RunnableConfig) -> _Run:
    return config["configurable"]["run"]


def _present_fields(fields: OcrFields) -> dict[str, str]:
    return {name: value.strip() for name, value in fields.model_dump().items()
            if value is not None and value.strip()}


# ------------------------------------------------------------- views of the state


def completed_capabilities(state: AgentState, plan: dict[str, PlannedTask]) -> list[Capability]:
    """Capabilities whose required task succeeded, in plan order."""
    return [task.capability for task in plan.values()
            if task.required and state.tasks.get(task.task_id) == TaskState.DONE]


def unrecovered_failures(state: AgentState, plan: dict[str, PlannedTask]) -> dict[str, str]:
    """``{capability: error code}`` for required tasks that failed or could not run."""
    last_error = {error.task_id: str(error.error_code) for error in state.errors
                  if error.error_code != ErrorCode.CONFLICT}
    failures: dict[str, str] = {}
    for task in plan.values():
        status = state.tasks.get(task.task_id)
        if not task.required or status not in (TaskState.FAILED, TaskState.SKIPPED):
            continue
        failures[str(task.capability)] = (
            last_error.get(task.task_id, "UNKNOWN") if status == TaskState.FAILED else "NOT_RUN")
    return failures


def conflicting_fields(state: AgentState) -> list[str]:
    """Field names with an unresolved conflict between extractors."""
    return [error.detail["field"] for error in state.errors
            if error.error_code == ErrorCode.CONFLICT]


def agent_context(state: AgentState, plan: dict[str, PlannedTask]) -> dict[str, Any]:
    """The read-only view an agent receives: earlier outputs, keyed as in docs/schemas.md 4.3.

    It is derived from ``AgentState`` alone, so an agent can only use what the shared state
    holds. A key is present only once the task that produces it has succeeded.
    """
    def done(task_id: str) -> bool:
        return state.tasks.get(task_id) == TaskState.DONE

    context: dict[str, Any] = {
        "completed_tasks": [str(c) for c in completed_capabilities(state, plan)],
        "unrecovered_failures": unrecovered_failures(state, plan),
        "conflicts": conflicting_fields(state),
    }
    if done(OCR):
        context["ocr_fields"] = OcrFields(**state.extracted_fields).model_dump()
    if done(VALIDATION) and state.checks is not None:
        context |= {"checks": state.checks.model_dump(mode="json"),
                    "missing_fields": list(state.missing_fields),
                    "validation_errors": list(state.validation_errors)}
    if done(RETRIEVAL):
        context |= {"evidence": [e.model_dump(mode="json") for e in state.evidence],
                    "evidence_status": str(state.evidence_status)}
    if done(KYC):
        context |= {"verification": str(state.verification.status),
                    "verification_source": state.verification.source,
                    "verification_mismatches": list(state.verification.mismatches)}
    if done(RISK):
        context |= {"risk_category": str(state.risk.category),
                    "risk_reasons": list(state.risk.reasons)}
    return context


# ----------------------------------------------------------------- the pipeline


class OrchestrAIPipeline:
    """The proposed orchestrator. The compiled graph is built once and reused for every case."""

    name = PipelineName.ORCHESTRAI

    def __init__(self, registry: AgentRegistry | None = None, clock: Clock = now,
                 *, cross_check: bool = settings.ORCHESTRAI_CROSS_CHECK) -> None:
        self._registry = registry or build_default_registry(clock=clock)
        self._clock = clock
        self._cross_check = cross_check
        self._graph = self._build_graph()

    def _build_graph(self) -> Any:
        graph = StateGraph(GraphState)
        graph.add_node("analyse_context", self._analyse_context)
        graph.add_node("plan_tasks", self._plan_tasks)
        graph.add_node("dispatch", self._dispatch)
        graph.add_node("monitor", self._monitor)
        graph.add_node("recover", self._recover)
        graph.add_node("finalise", self._finalise)
        graph.add_edge(START, "analyse_context")
        graph.add_edge("analyse_context", "plan_tasks")
        graph.add_edge("plan_tasks", "dispatch")
        graph.add_edge("dispatch", "monitor")
        graph.add_conditional_edges("monitor", self._route_after_monitor,
                                    {"recover": "recover", "dispatch": "dispatch",
                                     "finalise": "finalise"})
        graph.add_conditional_edges("recover", self._route_after_recover,
                                    {"dispatch": "dispatch", "finalise": "finalise"})
        graph.add_edge("finalise", END)
        return graph.compile()

    def graph_mermaid(self) -> str:
        """The compiled graph as a Mermaid diagram (generated, so it cannot drift from the code)."""
        return self._graph.get_graph().draw_mermaid()

    def run(self, case_view: CaseView, run_idx: int = 0) -> FinalResult:
        """Process one case. Never raises for a failing case."""
        if not isinstance(case_view, CaseView):
            raise TypeError(f"pipelines receive a CaseView, not {type(case_view).__name__}")
        run = _Run(case_view=case_view, run_idx=run_idx,
                   log=AuditLogger(case_view.case_id, self.name, self._clock))
        state = AgentState(request_id=case_view.case_id, document_type=case_view.document_type,
                           tasks={})
        try:
            self._graph.invoke(
                {"state": state, "plan": {}, "outcomes": [], "verdicts": []},
                {"configurable": {"run": run},
                 "recursion_limit": settings.ORCHESTRAI_MAX_GRAPH_STEPS})
            return self._result(run, state)
        except Exception as exc:  # a bug or an exhausted step budget: report it, never hide it
            return self._crashed(run, state, exc)

    # ---------------------------------------------------------- nodes: planning

    def _analyse_context(self, graph_state: GraphState, config: RunnableConfig
                         ) -> dict[str, Any]:
        """Deterministic context analysis: reads the CaseView only."""
        run, state = _run_of(config), graph_state["state"]
        case = run.case_view
        facts = [f"document_type:{case.document_type}", f"jurisdiction:{case.jurisdiction}",
                 f"ocr_quality:{case.document.ocr_quality}",
                 f"report_language:{case.report_language}"]
        if case.jurisdiction in settings.HIGH_RISK_JURISDICTIONS:
            facts.append("high_risk_jurisdiction")
        version = state.bump("context_analysed", self._clock)
        run.log.log("context_analyser", None, AuditEventType.STEP_COMPLETED, "success",
                    state_version=version, next_action="plan_tasks",
                    output_summary="; ".join(facts))
        return {"state": state}

    def _plan_tasks(self, graph_state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """Decompose the request into a task graph."""
        run, state = _run_of(config), graph_state["state"]
        tasks = [PlannedTask(OCR, Capability.OCR)]
        ocr_branch: tuple[str, ...] = ()
        if self._cross_check and self._registry.alternates(Capability.OCR):
            # A second extractor is the only way to notice two confident readings that disagree.
            tasks.append(PlannedTask(CROSSCHECK, Capability.OCR, needs_done=(OCR,),
                                     required=False))
            ocr_branch = (CROSSCHECK,)
        tasks += [
            PlannedTask(VALIDATION, Capability.VALIDATION, needs_done=(OCR,),
                        needs_settled=ocr_branch),
            PlannedTask(RETRIEVAL, Capability.RETRIEVAL),  # independent of the document branch
            PlannedTask(KYC, Capability.KYC, needs_done=(VALIDATION,)),
            PlannedTask(RISK, Capability.RISK, needs_done=(KYC,)),
            # Synthesis waits for both branches to finish, not to succeed: it must also report
            # a case that could not be completed.
            PlannedTask(SYNTHESIS, Capability.SYNTHESIS, needs_settled=(RISK, RETRIEVAL)),
        ]
        plan = {task.task_id: task for task in tasks}
        state.tasks = {task_id: TaskState.PENDING for task_id in plan}
        version = state.bump("planned", self._clock)
        note = summarize(list(plan), label="tasks") or ""
        if run.case_view.report_language != "en":
            note += "; translation:not_available"  # reserved capability, no agent in v1
        run.log.log("planner", None, AuditEventType.STEP_COMPLETED, "success",
                    state_version=version, next_action="dispatch", output_summary=note)
        return {"state": state, "plan": plan}

    # --------------------------------------------------------- nodes: execution

    def _ready(self, state: AgentState, plan: dict[str, PlannedTask]) -> list[PlannedTask]:
        return [
            task for task in plan.values()
            if state.tasks[task.task_id] == TaskState.PENDING
            and all(state.tasks[dep] == TaskState.DONE for dep in task.needs_done)
            and all(state.tasks[dep] in _SETTLED for dep in task.needs_settled)
        ]

    def _skip_blocked(self, run: _Run, state: AgentState, plan: dict[str, PlannedTask]) -> None:
        """Mark tasks that can never run because something they need did not succeed."""
        changed = True
        while changed:
            changed = False
            for task in plan.values():
                blocked_by = [dep for dep in task.needs_done
                              if state.tasks[dep] in (TaskState.FAILED, TaskState.SKIPPED)]
                if state.tasks[task.task_id] == TaskState.PENDING and blocked_by:
                    state.tasks[task.task_id] = TaskState.SKIPPED
                    version = state.bump(f"skipped:{task.task_id}", self._clock)
                    run.log.log(task.task_id, None, AuditEventType.STEP_FAILED, "skipped",
                                state_version=version,
                                next_action=f"blocked_by:{','.join(blocked_by)}")
                    changed = True

    def _select_agent(self, task: PlannedTask, plan: dict[str, PlannedTask]) -> str | None:
        """Choose the agent by capability: the assignment if recovery made one, else the primary.

        The cross-check must use an extractor the ``ocr`` task has not used; None if there is none.
        """
        if task.agent_id is not None:
            return task.agent_id
        if task.task_id == CROSSCHECK:
            used = set(plan[OCR].tried)
            unused = [agent.agent_id for agent in self._registry.agents_for(Capability.OCR)
                      if agent.agent_id not in used]
            return unused[0] if unused else None
        return self._registry.primary(task.capability).agent_id

    def _dispatch(self, graph_state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """Run every task whose dependencies are met."""
        run, state, plan = _run_of(config), graph_state["state"], graph_state["plan"]
        outcomes: list[Outcome] = []
        for task in self._ready(state, plan):
            agent_id = self._select_agent(task, plan)
            if agent_id is None:
                state.tasks[task.task_id] = TaskState.SKIPPED
                version = state.bump(f"skipped:{task.task_id}", self._clock)
                run.log.log(task.task_id, None, AuditEventType.STEP_COMPLETED, "skipped",
                            state_version=version, next_action="continue",
                            output_summary="no unused agent for this capability")
                continue
            outcomes.append(self._call(run, state, plan, task, agent_id))
        return {"state": state, "outcomes": outcomes, "verdicts": []}

    def _call(self, run: _Run, state: AgentState, plan: dict[str, PlannedTask],
              task: PlannedTask, agent_id: str) -> Outcome:
        task.attempt += 1
        task.tried.append(agent_id)
        state.tasks[task.task_id] = TaskState.RUNNING
        state.retry_count[task.task_id] = task.attempt - 1
        inputs = select_inputs(task.capability, run.case_view)
        if task.query is not None:
            inputs["query"] = task.query
        request = Task(task_id=task.task_id, capability=task.capability, inputs=inputs,
                       depends_on=[*task.needs_done, *task.needs_settled],
                       max_attempts=settings.MAX_ATTEMPTS_PER_TASK)
        run.log.log(task.task_id, agent_id, AuditEventType.STEP_STARTED, "started",
                    attempt=task.attempt, state_version=state.state_version,
                    input_summary=summarize(list(inputs), label="inputs"))
        agent = self._registry.get(agent_id)
        result = inject(agent, run.case_view, run.run_idx).run(
            request, MappingProxyType(agent_context(state, plan)), task.attempt)
        run.calls += 1
        run.sim_ms += result.simulated_latency_ms
        if task.task_id == OCR:
            run.ocr = result
        return Outcome(task.task_id, agent_id, task.attempt, result)

    # ----------------------------------------------------------- nodes: monitor

    def _monitor(self, graph_state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """Check every result of the last dispatch; merge what is acceptable into the state."""
        run, state, plan = _run_of(config), graph_state["state"], graph_state["plan"]
        verdicts: list[Verdict] = []
        for outcome in graph_state["outcomes"]:
            verdicts += self._inspect(run, state, plan[outcome.task_id], outcome)
        self._skip_blocked(run, state, plan)
        return {"state": state, "outcomes": [], "verdicts": verdicts}

    def _inspect(self, run: _Run, state: AgentState, task: PlannedTask, outcome: Outcome
                 ) -> list[Verdict]:
        result = outcome.result
        failure_code = result.error_code if result.status != ExecStatus.SUCCESS else None
        output = None
        if failure_code is None:
            try:
                output = OUTPUT_MODELS[task.capability].model_validate(result.output)
            except ValidationError:
                failure_code = ErrorCode.MALFORMED_OUTPUT  # "success" with an unusable payload
        if failure_code is not None or output is None:
            run.log.log(task.task_id, outcome.agent_id, AuditEventType.STEP_FAILED,
                        str(result.status), reason_code=failure_code, attempt=outcome.attempt,
                        latency_ms=result.simulated_latency_ms,
                        state_version=state.state_version, next_action="recovery",
                        output_summary=result.detail)
            return [Verdict("exec_failure", task.task_id, outcome.agent_id, failure_code)]

        verdicts = self._merge(state, task, outcome, output)
        if task.task_id == SYNTHESIS:
            run.synthesis = result.output
        state.tasks[task.task_id] = TaskState.DONE
        version = state.bump(f"merged:{task.task_id}", self._clock)
        signal = next((v.code for v in verdicts if v.code is not None), None)
        run.log.log(task.task_id, outcome.agent_id, AuditEventType.STEP_COMPLETED, "success",
                    reason_code=signal, attempt=outcome.attempt,
                    latency_ms=result.simulated_latency_ms, state_version=version,
                    next_action="recovery" if verdicts else "continue",
                    output_summary=summarize(list(result.output), label="outputs"))
        return verdicts

    def _merge(self, state: AgentState, task: PlannedTask, outcome: Outcome, output: Any
               ) -> list[Verdict]:
        """Write one accepted output into ``AgentState`` and return any business signals."""
        def verdict(kind: VerdictKind, code: ErrorCode | None = None, **detail: Any) -> Verdict:
            return Verdict(kind, task.task_id, outcome.agent_id, code, detail)

        if isinstance(output, OcrOutput):
            if output.ocr_confidence is not None:
                state.confidence[outcome.agent_id] = output.ocr_confidence
            reading = _present_fields(output.ocr_fields)
            if task.task_id == OCR:
                state.extracted_fields = reading
                return []
            return self._compare_readings(state, reading, verdict)
        if isinstance(output, ValidationOutput):
            state.checks = output.checks
            state.validation_errors = list(output.validation_errors)
            state.missing_fields = list(output.missing_fields)
            found = []
            if output.missing_fields:
                found.append(verdict("missing_fields", ErrorCode.MISSING_FIELDS))
            if output.checks.identity_consistency == CheckResult.FAIL:
                found.append(verdict("suspicious", reason="identity_consistency:fail"))
            return found
        if isinstance(output, RetrievalOutput):
            if task.task_id == REVIEW_POLICY:
                known = {evidence.source_id for evidence in state.evidence}
                state.evidence = [*state.evidence,
                                  *(e for e in output.evidence if e.source_id not in known)]
                return []
            state.evidence = list(output.evidence)
            state.evidence_status = output.evidence_status
            if output.evidence_status != EvidenceStatus.FOUND:
                return [verdict("no_evidence", ErrorCode.NO_EVIDENCE)]
            return []
        if isinstance(output, KycOutput):
            state.verification = VerificationState(
                status=output.verification, source=output.verification_source,
                mismatches=list(output.verification_mismatches))
            if output.verification in _SUSPICIOUS_VERIFICATION:
                return [verdict("suspicious", reason=f"verification:{output.verification}")]
            return []
        if isinstance(output, RiskOutput):
            state.risk = RiskState(category=output.risk_category,
                                   reasons=list(output.risk_reasons))
        return []  # the synthesis output is kept on the run by _inspect

    def _compare_readings(self, state: AgentState, second: dict[str, str], verdict: Any
                          ) -> list[Verdict]:
        """Cross-check a second accepted reading against the working one. Nothing is chosen."""
        working = state.extracted_fields
        differing = sorted(name for name in working.keys() & second.keys()
                           if working[name] != second[name])
        if differing:
            values = {name: {"working": working[name], "crosscheck": second[name]}
                      for name in differing}
            return [verdict("conflict", ErrorCode.CONFLICT, values=values)]
        missing = [name for name in settings.REQUIRED_FIELDS if name not in working]
        if missing:
            return [verdict("incomplete_extraction", ErrorCode.MISSING_FIELDS,
                            fill={name: second[name] for name in missing if name in second})]
        return []

    def _route_after_monitor(self, graph_state: GraphState) -> str:
        if graph_state["verdicts"]:
            return "recover"
        return self._route_after_recover(graph_state)

    def _route_after_recover(self, graph_state: GraphState) -> str:
        return "dispatch" if self._ready(graph_state["state"], graph_state["plan"]) else "finalise"

    # ---------------------------------------------------------- nodes: recovery

    def _recover(self, graph_state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """The recovery manager: one decision per monitor finding."""
        run, state, plan = _run_of(config), graph_state["state"], graph_state["plan"]
        for verdict in graph_state["verdicts"]:
            task = plan[verdict.task_id]
            if verdict.kind == "exec_failure":
                self._recover_failure(run, state, plan, task, verdict)
            elif verdict.kind == "no_evidence":
                self._recover_no_evidence(run, state, task, verdict)
            elif verdict.kind == "incomplete_extraction":
                self._recover_incomplete_extraction(run, state, task, verdict)
            elif verdict.kind == "missing_fields":
                self._escalate(run, state, plan, task, verdict, kind="stop_pending_evidence",
                               reason="missing_fields:" + ",".join(state.missing_fields),
                               add_review_task=False)
            elif verdict.kind == "conflict":
                self._record_conflict(run, state, verdict)
                self._escalate(run, state, plan, task, verdict, kind="replan_enhanced_review",
                               reason="conflict:" + ",".join(sorted(verdict.detail["values"])))
            else:  # suspicious
                self._escalate(run, state, plan, task, verdict, kind="replan_enhanced_review",
                               reason=verdict.detail["reason"])
        self._skip_blocked(run, state, plan)
        return {"state": state, "plan": plan, "verdicts": []}

    def _budget_left(self, run: _Run, task: PlannedTask) -> bool:
        return (task.attempt < settings.MAX_ATTEMPTS_PER_TASK
                and run.recovery_steps < settings.MAX_RECOVERY_STEPS)

    def _act(self, run: _Run, state: AgentState, action: RecoveryAction, *,
             code: ErrorCode | None, attempt: int, reruns: bool) -> None:
        """Record one recovery decision in the state and in the audit log."""
        if reruns:
            run.recovery_steps += 1
            state.tasks[action.task_id] = TaskState.PENDING
        state.recovery_actions.append(action)
        version = state.bump(f"recovery:tier{action.tier}:{action.kind}", self._clock)
        run.log.log("recovery_manager", action.from_agent, AuditEventType.RECOVERY_ACTION,
                    f"tier_{action.tier}", reason_code=code, attempt=attempt,
                    state_version=version, next_action=action.kind,
                    output_summary=f"{action.task_id}: {action.from_agent} -> {action.to_agent}")

    def _recover_failure(self, run: _Run, state: AgentState, plan: dict[str, PlannedTask],
                         task: PlannedTask, verdict: Verdict) -> None:
        """An agent call did not produce a usable result."""
        code = verdict.code or ErrorCode.INTERNAL
        reason = f"{task.task_id}:{code}"
        state.errors.append(StateError(task_id=task.task_id, agent_id=verdict.agent_id,
                                       error_code=code))

        def action(tier: int, kind: str, to_agent: str | None) -> RecoveryAction:
            return RecoveryAction(tier=tier, kind=kind, task_id=task.task_id,
                                  from_agent=verdict.agent_id, to_agent=to_agent, reason=reason)

        if not task.required:
            # Disclosed, not hidden: the case continues without this optional result.
            state.tasks[task.task_id] = TaskState.FAILED
            self._act(run, state, action(1, "continue_without_optional_task", None),
                      code=code, attempt=task.attempt, reruns=False)
            return
        untried = [agent.agent_id for agent in self._registry.agents_for(task.capability)
                   if agent.agent_id not in task.tried]
        if untried and self._budget_left(run, task):
            service = task.capability in SUBSTITUTABLE_SERVICES
            task.agent_id = untried[0]
            self._act(run, state,
                      action(2 if service else 1,
                             "service_substitution" if service else "alternate_agent",
                             untried[0]),
                      code=code, attempt=task.attempt, reruns=True)
        elif not untried and code in RETRYABLE and self._budget_left(run, task):
            self._act(run, state, action(1, "retry", verdict.agent_id),
                      code=code, attempt=task.attempt, reruns=True)
        else:
            state.tasks[task.task_id] = TaskState.FAILED
            self._act(run, state, action(3, "safe_stop", None),
                      code=code, attempt=task.attempt, reruns=False)

    def _recover_no_evidence(self, run: _Run, state: AgentState, task: PlannedTask,
                             verdict: Verdict) -> None:
        """Retrieval worked but found nothing: try the alternate query once, then escalate."""
        alternate = ALTERNATE_QUERIES.get(run.case_view.document_type)
        base = {"task_id": task.task_id, "from_agent": verdict.agent_id,
                "reason": f"{task.task_id}:{ErrorCode.NO_EVIDENCE}"}
        if task.query is None and alternate is not None and self._budget_left(run, task):
            task.query = alternate
            self._act(run, state,
                      RecoveryAction(tier=1, kind="alternate_query", to_agent=verdict.agent_id,
                                     **base),
                      code=ErrorCode.NO_EVIDENCE, attempt=task.attempt, reruns=True)
            return
        state.human_review.required = True
        state.human_review.reason = state.human_review.reason or "policy_evidence:insufficient"
        self._act(run, state,
                  RecoveryAction(tier=3, kind="escalate_insufficient_evidence", to_agent=None,
                                 **base),
                  code=ErrorCode.NO_EVIDENCE, attempt=task.attempt, reruns=False)

    def _recover_incomplete_extraction(self, run: _Run, state: AgentState, task: PlannedTask,
                                       verdict: Verdict) -> None:
        """The working reading lacks required fields; a second, agreeing reading may have them."""
        fill: dict[str, str] = verdict.detail["fill"]
        state.extracted_fields = state.extracted_fields | fill
        outcome = "filled:" + ",".join(sorted(fill)) if fill else "no_additional_fields"
        self._act(run, state,
                  RecoveryAction(tier=1, kind="re_extraction", task_id=OCR,
                                 from_agent=run.ocr.agent_id if run.ocr else None,
                                 to_agent=verdict.agent_id, reason=f"missing_fields:{outcome}"),
                  code=ErrorCode.MISSING_FIELDS, attempt=task.attempt, reruns=False)

    def _record_conflict(self, run: _Run, state: AgentState, verdict: Verdict) -> None:
        """Keep every conflicting value in the state; the audit log names the fields only."""
        working_agent = run.ocr.agent_id if run.ocr else "working"
        for name, values in sorted(verdict.detail["values"].items()):
            state.errors.append(StateError(
                task_id=verdict.task_id, agent_id=verdict.agent_id,
                error_code=ErrorCode.CONFLICT,
                detail={"field": name, "values": {working_agent: values["working"],
                                                  verdict.agent_id: values["crosscheck"]}}))
        run.log.log("monitor", verdict.agent_id, AuditEventType.CONFLICT_DETECTED, "conflict",
                    reason_code=ErrorCode.CONFLICT, state_version=state.state_version,
                    next_action="recovery",
                    output_summary=summarize(sorted(verdict.detail["values"])))

    def _escalate(self, run: _Run, state: AgentState, plan: dict[str, PlannedTask],
                  task: PlannedTask, verdict: Verdict, *, kind: str, reason: str,
                  add_review_task: bool = True) -> None:
        """Tier 3: change the plan so the case ends with a human, never with an approval."""
        state.human_review.required = True
        state.human_review.reason = state.human_review.reason or reason
        run.log.log("recovery_manager", None, AuditEventType.HUMAN_REVIEW_REQUIRED, "required",
                    reason_code=verdict.code, state_version=state.state_version,
                    next_action="human_review", output_summary=reason.split(":")[0])
        already_replanned = REVIEW_POLICY in plan
        if add_review_task and not already_replanned:
            plan[REVIEW_POLICY] = PlannedTask(REVIEW_POLICY, Capability.RETRIEVAL,
                                              query=REVIEW_POLICY_QUERY, required=False)
            state.tasks[REVIEW_POLICY] = TaskState.PENDING
            plan[SYNTHESIS].needs_settled = (*plan[SYNTHESIS].needs_settled, REVIEW_POLICY)
        elif add_review_task:
            return  # the plan already changed for an earlier signal; one Tier 3 action is enough
        self._act(run, state,
                  RecoveryAction(tier=3, kind=kind, task_id=task.task_id,
                                 from_agent=verdict.agent_id, to_agent=None, reason=reason),
                  code=verdict.code, attempt=max(task.attempt, 1), reruns=False)

    # ---------------------------------------------------------- nodes: decision

    def _finalise(self, graph_state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """Take the decision from the synthesis agent, or from the shared rules if it never ran."""
        run, state, plan = _run_of(config), graph_state["state"], graph_state["plan"]
        decision, summary = self._decision(run, state, plan)
        if state.human_review.required and not decision.automatic_approval_blocked:
            # An escalation can only add caution. This should be unreachable, because every
            # signal that escalates also blocks approval in the shared rules.
            decision = rules.Decision(
                final_status=FinalStatus.NEEDS_HUMAN_REVIEW,
                reasons=[f"escalation:{state.human_review.reason}"],
                automatic_approval_blocked=True)
            summary = summarise(decision)
        state.final_status = decision.final_status
        version = state.bump("final_decision", self._clock)
        run.log.log("pipeline", None, AuditEventType.FINAL_DECISION, str(decision.final_status),
                    state_version=version,
                    next_action="human_review" if decision.automatic_approval_blocked else "done",
                    output_summary=summarize(decision.reasons, label="reasons"))
        run.decision, run.summary = decision, summary
        return {"state": state}

    def _decision(self, run: _Run, state: AgentState, plan: dict[str, PlannedTask]
                  ) -> tuple[rules.Decision, str]:
        synthesis = run.synthesis
        if state.tasks.get(SYNTHESIS) == TaskState.DONE and synthesis is not None:
            decision = rules.Decision(
                final_status=synthesis["final_status"], reasons=synthesis["status_reasons"],
                automatic_approval_blocked=synthesis["automatic_approval_blocked"])
            return decision, synthesis["final_summary"]
        # The synthesis agent itself failed: decide with the same shared rules, and count the
        # missing synthesis as an unfinished required task (so the result is ``failed``).
        failures = unrecovered_failures(state, plan)
        facts = rules.DecisionFacts(
            required_tasks=[*rules.REQUIRED_TASKS, Capability.SYNTHESIS],
            completed_tasks=completed_capabilities(state, plan),
            unrecovered_failures=failures)
        decision = rules.decide_final_status(facts)
        return decision, summarise(decision)

    # ------------------------------------------------------------------ results

    def _check_summary(self, state: AgentState) -> CheckSummary:
        unknown = CheckResult.UNKNOWN
        checks = state.checks
        verification = state.verification.status
        return CheckSummary(
            required_fields=checks.required_fields if checks else unknown,
            format=checks.format if checks else unknown,
            expiry=checks.expiry if checks else unknown,
            identity_consistency=checks.identity_consistency if checks else unknown,
            verification=(VerifyResult.UNKNOWN if verification == "not_started"
                          else verification),
            policy_evidence=state.evidence_status,
        )

    def _audit(self, run: _Run) -> AuditSummary:
        return AuditSummary(events=run.log.events(), elapsed_ms_wall=run.wall_ms(),
                            elapsed_ms_simulated=run.sim_ms, agent_calls=run.calls)

    def _result(self, run: _Run, state: AgentState) -> FinalResult:
        if run.decision is None or run.summary is None:
            raise RuntimeError("the graph ended without reaching finalise")
        decision, checks = run.decision, self._check_summary(state)
        done = [TaskState.DONE == state.tasks.get(task_id) for task_id in
                (OCR, VALIDATION, RETRIEVAL, KYC, RISK, SYNTHESIS)]
        capabilities = (Capability.OCR, Capability.VALIDATION, Capability.RETRIEVAL,
                        Capability.KYC, Capability.RISK, Capability.SYNTHESIS)
        return FinalResult(
            request_id=state.request_id,
            pipeline=self.name,
            final_status=decision.final_status,
            status_reasons=decision.reasons,
            extracted_fields=dict(state.extracted_fields),
            ocr=OcrSummary(agent_id=run.ocr.agent_id if run.ocr else None,
                           status=run.ocr.status if run.ocr else None,
                           confidence=run.ocr.confidence if run.ocr else None),
            checks=checks,
            verification=VerificationSummary(status=checks.verification,
                                             source=state.verification.source),
            risk=state.risk,
            evidence=state.evidence,
            tasks_completed=[cap for cap, ok in zip(capabilities, done, strict=True) if ok],
            recovery_actions=state.recovery_actions,
            human_review=FinalReview(required=decision.automatic_approval_blocked),
            automatic_approval_blocked=decision.automatic_approval_blocked,
            final_summary=run.summary,
            audit=self._audit(run),
        )

    def _crashed(self, run: _Run, state: AgentState, exc: Exception) -> FinalResult:
        """Minimal safe result for an unexpected exception, marked ``crashed`` for the benchmark."""
        reason = f"INTERNAL:{type(exc).__name__}"
        run.log.log("pipeline", None, AuditEventType.UNHANDLED_EXCEPTION, "error",
                    reason_code=ErrorCode.INTERNAL, state_version=state.state_version,
                    next_action="stop", output_summary=type(exc).__name__)
        unknown = CheckResult.UNKNOWN
        return FinalResult(
            request_id=state.request_id,
            pipeline=self.name,
            final_status=FinalStatus.FAILED,
            status_reasons=[reason],
            extracted_fields={},
            ocr=OcrSummary(),
            checks=CheckSummary(required_fields=unknown, format=unknown, expiry=unknown,
                                identity_consistency=unknown, verification=VerifyResult.UNKNOWN,
                                policy_evidence=EvidenceStatus.UNKNOWN),
            verification=VerificationSummary(status=VerifyResult.UNKNOWN),
            risk=RiskState(),
            evidence=[],
            tasks_completed=[],
            recovery_actions=state.recovery_actions,
            human_review=FinalReview(required=True),
            automatic_approval_blocked=True,
            final_summary=f"{DISCLAIMER} Final status: failed. Reasons: {reason}. "
                          "Automatic approval blocked.",
            audit=self._audit(run),
            crashed=True,
        )
