"""Baseline 2: rule-based pipeline with predefined fallbacks.

The same six fixed steps as the Sequential framework run, plus a **fixed rule table**
(docs/architecture.md section 2). When a step ends in a way a rule names, that rule fires once:

- OCR low confidence / error      -> ``ocr_fallback``
- policy evidence insufficient    -> the alternate query
- connector HTTP 503 / timeout    -> ``mock_connector_b``
- malformed output (any step)     -> one retry of the same agent

What makes this a baseline rather than OrchestrAI:

- the rules are keyed on (step, trigger) and written in advance: nothing is chosen from the
  registry by capability, and nothing is re-planned;
- at most ``config.RULE_BASED_FALLBACKS_PER_STEP`` extra attempt per step; if that also fails,
  the run stops exactly as Sequential does;
- state is still the flat ``ctx`` dict, plus the list of rules that fired;
- there is no monitoring between steps, so nothing compares two extractors: a rule only ever
  reacts to the result of the step it belongs to.

Agents, fixtures, fault injection and ``rules.decide_final_status`` are shared with the other
pipelines; the baseline is not weakened to make OrchestrAI look better.
"""

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from orchestrai import config, rules
from orchestrai.agents.base import AgentRegistry, build_task
from orchestrai.agents.retrieval import ALTERNATE_QUERIES
from orchestrai.audit import AuditLogger, summarize
from orchestrai.clock import Clock, now
from orchestrai.faults import inject
from orchestrai.pipelines.sequential import STEPS, SequentialPipeline, _Run
from orchestrai.schemas import (
    AgentResult,
    AuditEventType,
    Capability,
    CaseView,
    ErrorCode,
    EvidenceStatus,
    ExecStatus,
    FinalResult,
    PipelineName,
    RecoveryAction,
    Task,
)

# Trigger for the one rule that reacts to a *business* signal: retrieval ran fine but found
# nothing. It reuses the NO_EVIDENCE code so the audit log needs no new vocabulary.
NO_EVIDENCE: str = ErrorCode.NO_EVIDENCE.value
ANY_STEP: str = "*"


@dataclass(frozen=True)
class FallbackRule:
    """One row of the rule table: on ``triggers`` at ``step``, try ``to_agent`` once."""

    rule_id: str
    step: str  # a step name from STEPS, or ANY_STEP
    triggers: frozenset[str]
    tier: int  # reported so recovery can be compared with OrchestrAI's tiers
    kind: str
    to_agent: str | None = None  # None = the same agent again
    alternate_query: bool = False


# Checked top to bottom; the first rule matching (step, trigger) fires.
RULE_TABLE: tuple[FallbackRule, ...] = (
    FallbackRule("R1-ocr-fallback", "extract",
                 frozenset({ErrorCode.LOW_CONFIDENCE, ErrorCode.TIMEOUT, ErrorCode.INTERNAL,
                            ErrorCode.OCR_ERROR, ErrorCode.NO_TEXT}),
                 tier=1, kind="alternate_agent", to_agent="ocr_fallback"),
    FallbackRule("R2-alternate-query", "kyc_checks.retrieve", frozenset({NO_EVIDENCE}),
                 tier=1, kind="alternate_query", alternate_query=True),
    FallbackRule("R3-connector-substitute", "kyc_checks.verify",
                 frozenset({ErrorCode.HTTP_503, ErrorCode.TIMEOUT}),
                 tier=2, kind="service_substitution", to_agent="mock_connector_b"),
    FallbackRule("R4-retry-malformed", ANY_STEP, frozenset({ErrorCode.MALFORMED_OUTPUT}),
                 tier=1, kind="retry"),
)


def find_rule(step: str, trigger: str) -> FallbackRule | None:
    """The first rule in the table for this step and trigger, or None."""
    for rule in RULE_TABLE:
        if rule.step in (step, ANY_STEP) and trigger in rule.triggers:
            return rule
    return None


def trigger_of(capability: Capability, result: AgentResult) -> str | None:
    """What a rule may react to in ``result``; None means the step ended cleanly."""
    if result.status != ExecStatus.SUCCESS:
        return str(result.error_code)
    if (capability == Capability.RETRIEVAL
            and result.output.get("evidence_status") == EvidenceStatus.INSUFFICIENT):
        return NO_EVIDENCE
    return None


@dataclass
class _RuleRun(_Run):
    """Sequential's bookkeeping plus the rule log."""

    recovery: list[RecoveryAction] = field(default_factory=list)


class RuleBasedPipeline(SequentialPipeline):
    """Baseline 2: the fixed steps, with one predefined fallback per step.

    Subclasses ``SequentialPipeline`` because it *is* that run plus a rule table: the stop,
    result-building and crash handling are deliberately the same code (D-89 keeps that class
    unchanged, so the additions live here).
    """

    name = PipelineName.RULE_BASED

    def __init__(self, registry: AgentRegistry | None = None, clock: Clock = now) -> None:
        super().__init__(registry=registry, clock=clock)

    def run(self, case_view: CaseView, run_idx: int = 0) -> FinalResult:
        """Run the fixed steps and rule table on one case. Never raises for a failing case."""
        if not isinstance(case_view, CaseView):
            raise TypeError(f"pipelines receive a CaseView, not {type(case_view).__name__}")
        run = _RuleRun(log=AuditLogger(case_view.case_id, self.name, self._clock))
        try:
            return self._run_steps(case_view, run_idx, run)
        except Exception as exc:  # a bug, not an expected failure: report it, don't hide it
            return self._crashed(case_view, run, exc)

    # ------------------------------------------------------------------ steps

    def _run_steps(self, case_view: CaseView, run_idx: int, run: _RuleRun) -> FinalResult:
        previous: list[str] = []
        for name, capability, agent_id in STEPS:
            if capability == Capability.SYNTHESIS:
                run.ctx["completed_tasks"] = [str(c) for c in run.done]
                run.ctx["unrecovered_failures"] = {}
            task = build_task(name, capability, case_view, depends_on=previous,
                              max_attempts=1 + config.RULE_BASED_FALLBACKS_PER_STEP)
            result = self._run_step_with_rules(case_view, run_idx, run, task, agent_id)
            if result.status != ExecStatus.SUCCESS:
                return self._stopped(case_view, run, name, capability, result)
            run.ctx.update(result.output)
            run.done.append(capability)
            previous = [name]

        decision = rules.Decision(
            final_status=run.ctx["final_status"],
            reasons=run.ctx["status_reasons"],
            automatic_approval_blocked=run.ctx["automatic_approval_blocked"],
        )
        return self._finish(case_view, run, decision, run.ctx["final_summary"])

    def _run_step_with_rules(self, case_view: CaseView, run_idx: int, run: _RuleRun,
                             task: Task, agent_id: str) -> AgentResult:
        """Run one step; while a rule matches and the budget allows, apply it and run again.

        Returns the result the step ends with. A weak-but-successful result that no rule could
        improve (still no evidence after the alternate query) is returned as it is: it is a
        business result, and the shared rules send it to review.
        """
        name, capability = task.task_id, task.capability
        attempt = 1
        while True:
            result = self._call(case_view, run_idx, run, task, agent_id, attempt)
            trigger = trigger_of(capability, result)
            rule = find_rule(name, trigger) if trigger is not None else None
            budget_left = attempt <= config.RULE_BASED_FALLBACKS_PER_STEP
            will_fall_back = rule is not None and budget_left
            self._log_step_end(run, name, agent_id, attempt, result, trigger, will_fall_back)
            if not will_fall_back:
                return result

            to_agent = rule.to_agent or agent_id
            run.recovery.append(RecoveryAction(
                tier=rule.tier, kind=rule.kind, task_id=name, from_agent=agent_id,
                to_agent=to_agent, reason=f"{rule.rule_id}:{trigger}"))
            run.log.log(name, to_agent, AuditEventType.RULE_FIRED, rule.rule_id,
                        reason_code=trigger, attempt=attempt, next_action=rule.kind,
                        output_summary=f"{agent_id} -> {to_agent}")
            if rule.alternate_query:
                task = _with_alternate_query(task, case_view)
            agent_id = to_agent
            attempt += 1

    def _call(self, case_view: CaseView, run_idx: int, run: _RuleRun, task: Task,
              agent_id: str, attempt: int) -> AgentResult:
        run.log.log(task.task_id, agent_id, "step_started", "started", attempt=attempt,
                    input_summary=summarize(list(task.inputs), label="inputs"))
        agent = self._registry.get(agent_id)
        result = inject(agent, case_view, run_idx).run(task, MappingProxyType(run.ctx), attempt)
        run.calls += 1
        run.sim_ms += result.simulated_latency_ms
        if task.capability == Capability.OCR:
            run.ocr = result  # the last reading tried; ctx only ever holds a successful one
        return result

    def _log_step_end(self, run: _RuleRun, name: str, agent_id: str, attempt: int,
                      result: AgentResult, trigger: str | None, will_fall_back: bool) -> None:
        """Exactly one closing event per started attempt, so a missing one shows as a gap."""
        if result.status != ExecStatus.SUCCESS:
            run.log.log(name, agent_id, "step_failed", str(result.status),
                        reason_code=result.error_code, attempt=attempt,
                        latency_ms=result.simulated_latency_ms,
                        next_action="fallback" if will_fall_back else "stop",
                        output_summary=result.detail)
            return
        run.log.log(name, agent_id, "step_completed", "success",
                    reason_code=trigger,  # NO_EVIDENCE when the step ran but found nothing
                    attempt=attempt, latency_ms=result.simulated_latency_ms,
                    next_action="fallback" if will_fall_back else "continue",
                    output_summary=summarize(list(result.output), label="outputs"))

    # ----------------------------------------------------------------- results

    def _finish(self, case_view: CaseView, run: _Run, decision: rules.Decision,
                summary: str) -> FinalResult:
        return _with_rule_log(super()._finish(case_view, run, decision, summary), run)

    def _crashed(self, case_view: CaseView, run: _Run, exc: Exception) -> FinalResult:
        return _with_rule_log(super()._crashed(case_view, run, exc), run)


def _with_alternate_query(task: Task, case_view: CaseView) -> Task:
    """The same retrieval task with the predefined second query for this document type."""
    query = ALTERNATE_QUERIES.get(case_view.document_type)
    if query is None:  # a rule table that names a query it does not have is a wiring bug
        raise KeyError(f"no alternate query for document type {case_view.document_type!r}")
    inputs: dict[str, Any] = {**task.inputs, "query": query}
    return task.model_copy(update={"inputs": inputs})


def _with_rule_log(result: FinalResult, run: _Run) -> FinalResult:
    """Sequential's result with the fired rules reported as recovery actions."""
    recovery = list(run.recovery) if isinstance(run, _RuleRun) else []
    return FinalResult.model_validate(result.model_dump() | {
        "recovery_actions": [action.model_dump() for action in recovery],
    })
