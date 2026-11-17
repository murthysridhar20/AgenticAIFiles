"""Sequential pipelines: the Baseline 1 OCR -> validation run, and the full framework run.

``SequentialBaseline1Pipeline`` (bottom of this file) is **Baseline 1 as reviewed**: it reads a
synthetic licence image with Docling, validates the extracted fields and stops there. KYC,
policy retrieval and risk are out of its scope and are reported as such, never as passed.

``SequentialPipeline`` is the earlier six-step framework run on the simulated JSON fixtures
(simulated OCR readings, mock KYC, keyword policy retrieval, risk). It is kept so the later
phases can reuse it; it is not part of Baseline 1.

The framework run is deliberately simple but not sabotaged (docs/pseudocode.md section 1):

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
from pathlib import Path
from types import MappingProxyType
from typing import Any

from orchestrai import rules
from orchestrai.agents import build_baseline1_registry, build_default_registry
from orchestrai.agents.base import AgentRegistry, build_task
from orchestrai.agents.synthesis import DISCLAIMER, summarise
from orchestrai.audit import AuditLogger, summarize
from orchestrai.clock import Clock, now
from orchestrai.faults import inject
from orchestrai.schemas import (
    AgentResult,
    AuditSummary,
    Baseline1Result,
    Capability,
    CaseView,
    CheckResult,
    CheckSummary,
    DocumentCaseView,
    DocumentChecks,
    DocumentOcrSummary,
    EvidenceStatus,
    ExecStatus,
    FinalResult,
    FinalReview,
    OcrSummary,
    PipelineName,
    RiskCategory,
    RiskState,
    Task,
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


# ------------------------------------------------------------------- Baseline 1

BASELINE1_STEPS: tuple[tuple[str, Capability, str], ...] = (
    ("extract", Capability.OCR, "ocr_docling"),
    ("validate", Capability.VALIDATION, "validation_document"),
)
# Reported on every Baseline 1 result so nobody mistakes "not run" for "passed".
NOT_IN_BASELINE1: tuple[Capability, ...] = (
    Capability.RETRIEVAL, Capability.KYC, Capability.RISK, Capability.SYNTHESIS,
)
BASELINE1_SCOPE_NOTE = ("Baseline 1 scope: OCR and validation only; "
                        "KYC, policy retrieval and risk were not run.")
_OCR_STOPS = frozenset({ExecStatus.ERROR, ExecStatus.INVALID_OUTPUT})


def _baseline1_summary(decision: rules.Decision) -> str:
    parts = [DISCLAIMER, BASELINE1_SCOPE_NOTE, f"Final status: {decision.final_status}."]
    if decision.reasons:
        parts.append("Reasons: " + "; ".join(decision.reasons) + ".")
    if decision.automatic_approval_blocked:
        parts.append("Automatic approval blocked.")
    return " ".join(parts)


@dataclass
class _Baseline1Run:
    """Bookkeeping for one Baseline 1 run."""

    log: AuditLogger
    ctx: dict[str, Any] = field(default_factory=dict)
    done: list[Capability] = field(default_factory=list)
    calls: int = 0
    ocr: AgentResult | None = None
    validation_completed: bool = False
    wall_start: float = field(default_factory=time.perf_counter)

    def wall_ms(self) -> float:
        return round((time.perf_counter() - self.wall_start) * 1000, 3)


class SequentialBaseline1Pipeline:
    """Baseline 1: receive image -> Docling OCR -> validation -> decision. Nothing else runs.

    - OCR that cannot process the image (``error`` / ``invalid_output``) stops the run: ``failed``.
    - Low OCR confidence does *not* stop it: validation still runs and the case goes to review.
    - The decision comes from the shared ``rules.decide_baseline1_status``.
    - Latency in the audit log is **measured** wall time (real OCR), not simulated.
    """

    name = PipelineName.SEQUENTIAL
    scope = "ocr_validation"

    def __init__(self, image_root: Path, registry: AgentRegistry | None = None,
                 clock: Clock = now) -> None:
        self._image_root = Path(image_root)
        self._registry = registry or build_baseline1_registry(clock=clock)
        self._clock = clock

    def run(self, case_view: DocumentCaseView, run_idx: int = 0) -> Baseline1Result:
        """Process one synthetic image. Never raises for a failing case."""
        if not isinstance(case_view, DocumentCaseView):
            raise TypeError(
                f"Baseline 1 receives a DocumentCaseView, not {type(case_view).__name__}")
        run = _Baseline1Run(log=AuditLogger(case_view.case_id, self.name, self._clock))
        try:
            return self._run_steps(case_view, run)
        except Exception as exc:  # a bug, not an expected failure: report it, never hide it
            return self._crashed(case_view, run, exc)

    def _run_steps(self, case_view: DocumentCaseView, run: _Baseline1Run) -> Baseline1Result:
        image_path = (self._image_root / case_view.image.path).resolve()
        for name, capability, agent_id in BASELINE1_STEPS:
            agent = self._registry.get(agent_id)
            inputs = {"image_path": str(image_path)} if capability == Capability.OCR else {}
            task = Task(task_id=name, capability=capability, inputs=inputs)
            run.log.log(name, agent_id, "step_started", "started",
                        input_summary=summarize(list(task.inputs), label="inputs"))
            started = time.perf_counter()
            result = agent.run(task, MappingProxyType(run.ctx))
            took_ms = int(round((time.perf_counter() - started) * 1000))
            run.calls += 1
            if capability == Capability.OCR:
                run.ocr = result

            if capability == Capability.OCR:
                stops = result.status in _OCR_STOPS
            else:
                stops = result.status != ExecStatus.SUCCESS
            if stops:
                run.log.log(name, agent_id, "step_failed", str(result.status),
                            reason_code=result.error_code, latency_ms=took_ms,
                            next_action="stop", output_summary=result.detail)
                break

            run.ctx.update(result.output)
            run.done.append(capability)
            if capability == Capability.VALIDATION:
                run.validation_completed = True
            run.log.log(name, agent_id, "step_completed", str(result.status),
                        reason_code=result.error_code, latency_ms=took_ms,
                        next_action="continue",
                        output_summary=result.detail
                        or summarize(list(result.output), label="outputs"))

        facts = rules.Baseline1Facts(
            ocr_status=run.ocr.status if run.ocr else None,
            ocr_error_code=str(run.ocr.error_code) if run.ocr and run.ocr.error_code else None,
            validation_completed=run.validation_completed,
            missing_fields=run.ctx.get("missing_fields", []),
            **({"checks": run.ctx["checks"]} if "checks" in run.ctx else {}),
        )
        return self._finish(case_view, run, rules.decide_baseline1_status(facts))

    def _finish(self, case_view: DocumentCaseView, run: _Baseline1Run,
                decision: rules.Decision) -> Baseline1Result:
        run.log.log("pipeline", None, "final_decision", str(decision.final_status),
                    next_action="human_review" if decision.automatic_approval_blocked else "done",
                    output_summary=summarize(decision.reasons, label="reasons"))
        ocr = run.ocr
        fields = run.ctx.get("ocr_fields") or {}
        checks = run.ctx.get("checks")
        return Baseline1Result(
            request_id=case_view.case_id,
            pipeline=self.name,
            final_status=decision.final_status,
            status_reasons=decision.reasons,
            extracted_fields={k: v for k, v in fields.items() if v is not None},
            ocr=DocumentOcrSummary(
                agent_id=ocr.agent_id if ocr else None,
                status=ocr.status if ocr else None,
                confidence=ocr.confidence if ocr else None,
                error_code=ocr.error_code if ocr else None,
                detail=ocr.detail if ocr else None,
            ),
            checks=DocumentChecks.model_validate(checks) if checks is not None else None,
            missing_fields=run.ctx.get("missing_fields", []),
            tasks_completed=run.done,
            tasks_not_in_scope=list(NOT_IN_BASELINE1),
            automatic_approval_blocked=decision.automatic_approval_blocked,
            final_summary=_baseline1_summary(decision),
            audit=AuditSummary(events=run.log.events(), elapsed_ms_wall=run.wall_ms(),
                               elapsed_ms_simulated=0, agent_calls=run.calls),
        )

    def _crashed(self, case_view: DocumentCaseView, run: _Baseline1Run,
                 exc: Exception) -> Baseline1Result:
        reason = f"INTERNAL:{type(exc).__name__}"
        run.log.log("pipeline", None, "unhandled_exception", "error", reason_code="INTERNAL",
                    next_action="stop", output_summary=type(exc).__name__)
        decision = rules.Decision(final_status="failed", reasons=[reason],
                                  automatic_approval_blocked=True)
        return Baseline1Result(
            request_id=case_view.case_id,
            pipeline=self.name,
            final_status="failed",
            status_reasons=[reason],
            extracted_fields={},
            ocr=DocumentOcrSummary(),
            checks=None,
            missing_fields=[],
            tasks_completed=run.done,
            tasks_not_in_scope=list(NOT_IN_BASELINE1),
            automatic_approval_blocked=True,
            final_summary=_baseline1_summary(decision),
            audit=AuditSummary(events=run.log.events(), elapsed_ms_wall=run.wall_ms(),
                               elapsed_ms_simulated=0, agent_calls=run.calls),
            crashed=True,
        )

