"""Baseline 1: fixed-order sequential pipeline.

Deliberately simple but not sabotaged (docs/pseudocode.md section 1):

- fixed order, fixed agents (primaries only), **one attempt per step**;
- stops at the first non-success *execution* status: no retry, fallback, substitution or
  re-routing, so ``recovery_actions`` is always empty;
- minimal shared state: one flat ``ctx`` dict, no ``AgentState``, no versions;
- the final status comes from the shared ``rules.decide_final_status``;
- every step is logged through ``AuditLogger``.

A business result such as a KYC mismatch is *not* a stop: that step succeeded, so the run
continues and the shared rules send the case to review.
"""

import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from orchestrai import rules
from orchestrai.agents import build_default_registry
from orchestrai.agents.base import AgentRegistry, build_task
from orchestrai.agents.synthesis import DISCLAIMER, summarise
from orchestrai.audit import AuditLogger, summarize
from orchestrai.clock import Clock, now
from orchestrai.faults import inject
from orchestrai.schemas import (
    AgentResult,
    AuditSummary,
    Capability,
    CaseView,
    CheckResult,
    CheckSummary,
    EvidenceStatus,
    ExecStatus,
    FinalResult,
    FinalReview,
    OcrSummary,
    PipelineName,
    RiskCategory,
    RiskState,
    VerificationSummary,
    VerifyResult,
)

# (step name, capability, agent id) in the fixed order of the Sequential diagram
STEPS: tuple[tuple[str, Capability, str], ...] = (
    ("extract", Capability.OCR, "ocr_primary"),                          # Step 1
    ("validate", Capability.VALIDATION, "validation_rules"),             # Step 2
    ("kyc_checks.retrieve", Capability.RETRIEVAL, "retrieval_keyword"),  # Step 3a
    ("kyc_checks.verify", Capability.KYC, "mock_connector_a"),           # Step 3b
    ("kyc_checks.risk", Capability.RISK, "risk_rules"),                  # Step 3c
    ("report", Capability.SYNTHESIS, "synthesis_template"),              # Step 4
)

# Every step must finish, including the report step that makes the decision.
ALL_STEP_CAPABILITIES: tuple[Capability, ...] = tuple(cap for _, cap, _ in STEPS)


@dataclass
class _Run:
    """Bookkeeping for one run."""

    log: AuditLogger
    ctx: dict[str, Any] = field(default_factory=dict)  # the flat shared state
    done: list[Capability] = field(default_factory=list)
    calls: int = 0
    sim_ms: int = 0
    ocr: AgentResult | None = None
    wall_start: float = field(default_factory=time.perf_counter)

    def wall_ms(self) -> float:
        return round((time.perf_counter() - self.wall_start) * 1000, 3)


class SequentialPipeline:
    """Baseline 1: Receive -> Extract -> Validate -> KYC Checks -> Generate Report -> Output."""

    name = PipelineName.SEQUENTIAL

    def __init__(self, registry: AgentRegistry | None = None, clock: Clock = now) -> None:
        self._registry = registry or build_default_registry(clock=clock)
        self._clock = clock

    def run(self, case_view: CaseView, run_idx: int = 0) -> FinalResult:
        """Run the fixed steps on one case. Never raises for a failing case."""
        if not isinstance(case_view, CaseView):
            raise TypeError(f"pipelines receive a CaseView, not {type(case_view).__name__}")
        run = _Run(log=AuditLogger(case_view.case_id, self.name, self._clock))
        try:
            return self._run_steps(case_view, run_idx, run)
        except Exception as exc:  # a bug, not an expected failure: report it, don't hide it
            return self._crashed(case_view, run, exc)

    # ------------------------------------------------------------------ steps

    def _run_steps(self, case_view: CaseView, run_idx: int, run: _Run) -> FinalResult:
        previous: list[str] = []
        for name, capability, agent_id in STEPS:
            if capability == Capability.SYNTHESIS:
                run.ctx["completed_tasks"] = [str(c) for c in run.done]
                run.ctx["unrecovered_failures"] = {}
            agent = self._registry.get(agent_id)
            task = build_task(name, capability, case_view, depends_on=previous)
            run.log.log(name, agent_id, "step_started", "started",
                        input_summary=summarize(list(task.inputs), label="inputs"))

            result = inject(agent, case_view, run_idx).run(task, MappingProxyType(run.ctx))
            run.calls += 1
            run.sim_ms += result.simulated_latency_ms
            if capability == Capability.OCR:
                run.ocr = result

            if result.status != ExecStatus.SUCCESS:  # no retry, no fallback, no reroute
                run.log.log(name, agent_id, "step_failed", str(result.status),
                            reason_code=result.error_code,
                            latency_ms=result.simulated_latency_ms,
                            next_action="stop", output_summary=result.detail)
                return self._stopped(case_view, run, name, capability, result)

            run.ctx.update(result.output)  # no confidence bookkeeping, no state versions
            run.done.append(capability)
            run.log.log(name, agent_id, "step_completed", "success",
                        latency_ms=result.simulated_latency_ms, next_action="continue",
                        output_summary=summarize(list(result.output), label="outputs"))
            previous = [name]

        decision = rules.Decision(
            final_status=run.ctx["final_status"],
            reasons=run.ctx["status_reasons"],
            automatic_approval_blocked=run.ctx["automatic_approval_blocked"],
        )
        return self._finish(case_view, run, decision, run.ctx["final_summary"])

    def _stopped(self, case_view: CaseView, run: _Run, step: str, capability: Capability,
                 result: AgentResult) -> FinalResult:
        """A step did not succeed: decide through the shared rules (always ``failed`` here)."""
        code = str(result.error_code)
        not_run = [c for c in ALL_STEP_CAPABILITIES if c not in run.done and c != capability]
        facts = rules.DecisionFacts(
            required_tasks=list(ALL_STEP_CAPABILITIES),
            completed_tasks=run.done,
            unrecovered_failures={str(capability): code} | {str(c): "NOT_RUN" for c in not_run},
        )
        decision = rules.decide_final_status(facts)
        decision = decision.model_copy(update={"reasons": [f"{step}:{code}", *decision.reasons]})
        return self._finish(case_view, run, decision, summarise(decision))

    # ----------------------------------------------------------------- results

    def _finish(self, case_view: CaseView, run: _Run, decision: rules.Decision,
                summary: str) -> FinalResult:
        run.log.log("pipeline", None, "final_decision", str(decision.final_status),
                    next_action="human_review" if decision.automatic_approval_blocked else "done",
                    output_summary=summarize(decision.reasons, label="reasons"))
        ctx = run.ctx
        checks = ctx.get("checks") or {}
        unknown = CheckResult.UNKNOWN
        verification = ctx.get("verification", VerifyResult.UNKNOWN)
        return FinalResult(
            request_id=case_view.case_id,
            pipeline=self.name,
            final_status=decision.final_status,
            status_reasons=decision.reasons,
            extracted_fields={k: v for k, v in (ctx.get("ocr_fields") or {}).items()
                              if v is not None},
            ocr=OcrSummary(
                agent_id=run.ocr.agent_id if run.ocr else None,
                status=run.ocr.status if run.ocr else None,
                confidence=run.ocr.confidence if run.ocr else None,
            ),
            checks=CheckSummary(
                required_fields=checks.get("required_fields", unknown),
                format=checks.get("format", unknown),
                expiry=checks.get("expiry", unknown),
                identity_consistency=checks.get("identity_consistency", unknown),
                verification=verification,
                policy_evidence=ctx.get("evidence_status", EvidenceStatus.UNKNOWN),
            ),
            verification=VerificationSummary(status=verification,
                                             source=ctx.get("verification_source")),
            risk=RiskState(category=ctx.get("risk_category", RiskCategory.UNKNOWN),
                           reasons=ctx.get("risk_reasons", [])),
            evidence=ctx.get("evidence", []),
            tasks_completed=run.done,
            recovery_actions=[],
            human_review=FinalReview(required=decision.automatic_approval_blocked),
            automatic_approval_blocked=decision.automatic_approval_blocked,
            final_summary=summary,
            audit=AuditSummary(events=run.log.events(), elapsed_ms_wall=run.wall_ms(),
                               elapsed_ms_simulated=run.sim_ms, agent_calls=run.calls),
        )

    def _crashed(self, case_view: CaseView, run: _Run, exc: Exception) -> FinalResult:
        """Minimal safe result for an unexpected exception, marked ``crashed`` for the benchmark."""
        reason = f"INTERNAL:{type(exc).__name__}"
        run.log.log("pipeline", None, "unhandled_exception", "error", reason_code="INTERNAL",
                    next_action="stop", output_summary=type(exc).__name__)
        unknown = CheckResult.UNKNOWN
        return FinalResult(
            request_id=case_view.case_id,
            pipeline=self.name,
            final_status="failed",
            status_reasons=[reason],
            extracted_fields={},
            ocr=OcrSummary(),
            checks=CheckSummary(required_fields=unknown, format=unknown, expiry=unknown,
                                identity_consistency=unknown, verification=VerifyResult.UNKNOWN,
                                policy_evidence=EvidenceStatus.UNKNOWN),
            verification=VerificationSummary(status=VerifyResult.UNKNOWN),
            risk=RiskState(),
            evidence=[],
            tasks_completed=run.done,
            recovery_actions=[],
            human_review=FinalReview(required=True),
            automatic_approval_blocked=True,
            final_summary=f"{DISCLAIMER} Final status: failed. Reasons: {reason}. "
                          "Automatic approval blocked.",
            audit=AuditSummary(events=run.log.events(), elapsed_ms_wall=run.wall_ms(),
                               elapsed_ms_simulated=run.sim_ms, agent_calls=run.calls),
            crashed=True,
        )
