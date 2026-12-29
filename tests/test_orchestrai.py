"""Tests for the OrchestrAI pipeline: plan, monitoring, three recovery tiers and audit trail."""

import pytest

from helpers import load_case, view
from orchestrai import config
from orchestrai.benchmark import run_one, silent_failures
from orchestrai.faults import observe_calls
from orchestrai.pipelines import PIPELINES, get_pipeline
from orchestrai.pipelines.orchestrai import OrchestrAIPipeline
from orchestrai.schemas import (
    AuditEventType,
    CaseInput,
    CaseView,
    FinalResult,
    FinalStatus,
    PipelineName,
)

ALL_CASES = [f"CASE-{number:03d}" for number in range(1, 11)]

# (tier, kind) of every recovery action, in order, per hand-written case.
EXPECTED_ACTIONS: dict[str, list[tuple[int, str]]] = {
    # CASE-001 has no second reading: the optional cross-check fails and that is disclosed.
    "CASE-001": [(1, "continue_without_optional_task")],
    "CASE-002": [(1, "alternate_agent")],
    "CASE-003": [(1, "continue_without_optional_task"), (2, "service_substitution")],
    "CASE-004": [(1, "continue_without_optional_task"), (3, "replan_enhanced_review")],
    "CASE-005": [(1, "alternate_query"), (1, "continue_without_optional_task")],
    "CASE-006": [(3, "replan_enhanced_review")],
    "CASE-007": [(1, "continue_without_optional_task"), (3, "stop_pending_evidence")],
    "CASE-008": [(1, "continue_without_optional_task")],
    "CASE-009": [(1, "continue_without_optional_task"), (3, "replan_enhanced_review")],
    "CASE-010": [(1, "alternate_agent"), (3, "safe_stop")],
}


@pytest.fixture(scope="module")
def pipeline() -> OrchestrAIPipeline:
    return OrchestrAIPipeline()


def run(pipeline: OrchestrAIPipeline, case_view: CaseView) -> FinalResult:
    return pipeline.run(case_view)


def actions(result: FinalResult) -> list[tuple[int, str]]:
    return [(action.tier, action.kind) for action in result.recovery_actions]


def events(result: FinalResult, event: AuditEventType) -> list:
    return [e for e in result.audit.events if e.event == event]


# ------------------------------------------------------------ the ten fixtures


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_final_status_matches_ground_truth(pipeline, case_id: str) -> None:
    case = load_case(case_id)
    result = run(pipeline, case.to_view())
    assert result.final_status == case.ground_truth.expected_final_status
    assert result.risk.category == case.ground_truth.risk_category
    assert result.checks == case.ground_truth.checks
    assert not result.crashed


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_recovery_actions_per_case(pipeline, case_id: str) -> None:
    assert actions(run(pipeline, view(case_id))) == EXPECTED_ACTIONS[case_id]


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_no_silent_failures(pipeline, case_id: str) -> None:
    result, calls = run_one(pipeline, load_case(case_id), rep=0)
    assert silent_failures(result, calls) == []


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_audit_trail_is_complete(pipeline, case_id: str) -> None:
    with observe_calls() as calls:
        result = run(pipeline, view(case_id))
    log = result.audit.events
    assert [e.event_id for e in log] == list(range(1, len(log) + 1))
    assert log[-1].event == AuditEventType.FINAL_DECISION
    assert log[-1].status == result.final_status
    started = events(result, AuditEventType.STEP_STARTED)
    assert len(started) == len(calls) == result.audit.agent_calls
    # Every started attempt has exactly one closing event for the same task, agent and attempt.
    closing = [(e.component, e.agent_id, e.attempt) for e in log
               if e.event in (AuditEventType.STEP_COMPLETED, AuditEventType.STEP_FAILED)
               and e.agent_id is not None]
    assert sorted(closing) == sorted((e.component, e.agent_id, e.attempt) for e in started)
    # Every recovery action in the result has its own audit event.
    assert len(events(result, AuditEventType.RECOVERY_ACTION)) == len(result.recovery_actions)
    # State versions only ever move forward.
    versions = [e.state_version for e in log if e.state_version is not None]
    assert versions == sorted(versions) and versions[-1] > versions[0]


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_runs_are_deterministic(pipeline, case_id: str) -> None:
    def comparable(result: FinalResult) -> dict:
        data = result.model_dump()
        data["audit"]["elapsed_ms_wall"] = 0
        return data
    assert comparable(run(pipeline, view(case_id))) == comparable(run(pipeline, view(case_id)))


# ------------------------------------------------------------- recovery tiers


def test_tier1_fallback_ocr_ignores_the_rejected_reading(pipeline) -> None:
    result = run(pipeline, view("CASE-002"))
    assert result.ocr.agent_id == "ocr_fallback"
    assert result.extracted_fields["name"] == "Ravi Sample"  # not the misread primary value
    assert "conflict" not in " ".join(result.status_reasons)


def test_tier2_substitution_is_disclosed(pipeline) -> None:
    result = run(pipeline, view("CASE-003"))
    substitution = result.recovery_actions[-1]
    assert (substitution.from_agent, substitution.to_agent) == (
        "mock_connector_a", "mock_connector_b")
    assert result.verification.source == "mock_connector_b (simulated)"
    failed = events(result, AuditEventType.STEP_FAILED)
    assert [(e.agent_id, e.reason_code) for e in failed if e.component == "kyc"] == [
        ("mock_connector_a", "HTTP_503")]


def test_tier3_conflict_keeps_both_values_and_blocks_approval(pipeline) -> None:
    result = run(pipeline, view("CASE-006"))
    assert result.final_status == FinalStatus.NEEDS_HUMAN_REVIEW
    assert result.automatic_approval_blocked and result.human_review.required
    assert "conflict:valid_till" in result.status_reasons
    assert len(events(result, AuditEventType.CONFLICT_DETECTED)) == 1
    assert len(events(result, AuditEventType.HUMAN_REVIEW_REQUIRED)) == 1
    # The re-plan fetched the human-review policy for the reviewer.
    assert "POLICY-REVIEW-04" in {evidence.source_id for evidence in result.evidence}
    # The audit log names the conflicting field but never its values.
    text = " ".join(str(e.output_summary) for e in result.audit.events)
    assert "2030-06-11" not in text and "2028-06-11" not in text


def test_conflict_is_missed_when_cross_check_is_off() -> None:
    result = OrchestrAIPipeline(cross_check=False).run(view("CASE-006"))
    assert result.final_status == FinalStatus.VERIFIED_IN_SIMULATION  # the ablation's cost
    assert result.recovery_actions == []


def test_missing_fields_stop_with_pending_evidence(pipeline) -> None:
    result = run(pipeline, view("CASE-007"))
    assert result.final_status == FinalStatus.PENDING_EVIDENCE
    assert result.status_reasons == ["missing_fields:valid_till,address"]
    assert result.verification.status == "match"  # the remaining checks still ran


def test_suspicious_case_escalates_once(pipeline) -> None:
    result = run(pipeline, view("CASE-004"))  # identity failure and an inconclusive registry
    assert [a.tier for a in result.recovery_actions].count(3) == 1
    assert len(events(result, AuditEventType.HUMAN_REVIEW_REQUIRED)) == 2


def test_business_failure_needs_no_recovery(pipeline) -> None:
    result = run(pipeline, view("CASE-008"))  # expired licence: every agent ran fine
    assert [a.tier for a in result.recovery_actions if a.kind
            != "continue_without_optional_task"] == []
    assert "check:expiry:fail" in result.status_reasons


# ------------------------------------------------------------ fault overrides


def test_both_connectors_down_is_a_safe_stop(pipeline) -> None:
    result = run(pipeline, view("CASE-003", substitute_service_status=503))
    assert result.final_status == FinalStatus.FAILED
    assert actions(result)[-2:] == [(2, "service_substitution"), (3, "safe_stop")]
    assert "task_not_completed:kyc:HTTP_503" in result.status_reasons
    assert "task_not_completed:risk:NOT_RUN" in result.status_reasons


def test_malformed_connector_output_is_substituted(pipeline) -> None:
    result = run(pipeline, view("CASE-001", malformed_output_agent="mock_connector_a"))
    assert result.final_status == FinalStatus.VERIFIED_IN_SIMULATION
    assert (2, "service_substitution") in actions(result)


@pytest.mark.parametrize("agent_id", ["validation_rules", "retrieval_keyword", "risk_rules",
                                      "synthesis_template"])
def test_agent_without_alternate_is_retried_once_then_stopped(pipeline, agent_id: str) -> None:
    data = load_case("CASE-001").model_dump()
    data["faults"]["malformed_output_agent"] = agent_id
    result, calls = run_one(pipeline, CaseInput.model_validate(data), rep=0)
    assert result.final_status == FinalStatus.FAILED and not result.crashed
    assert [c.agent_id for c in calls].count(agent_id) == config.MAX_ATTEMPTS_PER_TASK
    kinds = [kind for _, kind in actions(result)]
    assert kinds.count("retry") == 1 and "safe_stop" in kinds
    assert silent_failures(result, calls) == []


def test_no_evidence_from_any_query_escalates(pipeline) -> None:
    result = run(pipeline, view("CASE-001", retrieval_always_empty=True))
    assert result.final_status == FinalStatus.NEEDS_HUMAN_REVIEW
    assert "policy_evidence:insufficient" in result.status_reasons
    kinds = [kind for _, kind in actions(result)]
    assert kinds.index("alternate_query") < kinds.index("escalate_insufficient_evidence")


def test_second_reading_fills_fields_the_first_one_missed(pipeline) -> None:
    case_view = view("CASE-006")
    fallback_fields = case_view.document.fallback_ocr.fields.model_copy(
        update={"valid_till": "2030-06-11"})  # remove the conflict
    primary_fields = case_view.document.primary_ocr.fields.model_copy(update={"address": None})
    document = case_view.document.model_copy(update={
        "primary_ocr": case_view.document.primary_ocr.model_copy(
            update={"fields": primary_fields}),
        "fallback_ocr": case_view.document.fallback_ocr.model_copy(
            update={"fields": fallback_fields})})
    result = run(pipeline, case_view.model_copy(update={"document": document}))
    assert result.final_status == FinalStatus.VERIFIED_IN_SIMULATION
    assert result.extracted_fields["address"] == "6 Mock Marg, Sample City"
    assert actions(result) == [(1, "re_extraction")]


def test_forced_mismatch_is_a_business_result_not_an_outage(pipeline) -> None:
    result = run(pipeline, view("CASE-001", force_mismatch=True))
    assert result.final_status == FinalStatus.NEEDS_HUMAN_REVIEW
    assert result.verification.status == "mismatch"
    assert not [e for e in events(result, AuditEventType.STEP_FAILED) if e.component == "kyc"]
    assert (3, "replan_enhanced_review") in actions(result)


# ------------------------------------------------------------------- bounds


@pytest.mark.parametrize("case_id", ALL_CASES)
def test_attempts_and_recovery_steps_are_bounded(pipeline, case_id: str) -> None:
    result = run(pipeline, view(case_id))
    assert max(e.attempt for e in result.audit.events) <= config.MAX_ATTEMPTS_PER_TASK
    reruns = [a for a in result.recovery_actions if a.kind in (
        "alternate_agent", "service_substitution", "retry", "alternate_query")]
    assert len(reruns) <= config.MAX_RECOVERY_STEPS


def test_exhausted_graph_budget_is_reported_as_a_crash(monkeypatch) -> None:
    monkeypatch.setattr(config, "ORCHESTRAI_MAX_GRAPH_STEPS", 3)
    result = OrchestrAIPipeline().run(view("CASE-001"))
    assert result.crashed and result.final_status == FinalStatus.FAILED
    assert result.audit.events[-1].event == AuditEventType.UNHANDLED_EXCEPTION


# ------------------------------------------------------------------- wiring


def test_registered_under_the_common_interface() -> None:
    assert set(PIPELINES) == {"sequential", "rule_based", "orchestrai"}
    assert get_pipeline("orchestrai").name == PipelineName.ORCHESTRAI


def test_rejects_a_case_with_ground_truth(pipeline) -> None:
    with pytest.raises(TypeError):
        pipeline.run(load_case("CASE-001"))  # type: ignore[arg-type]


def test_graph_is_cyclic_with_the_documented_nodes(pipeline) -> None:
    diagram = pipeline.graph_mermaid()
    for node in ("analyse_context", "plan_tasks", "dispatch", "monitor", "recover", "finalise"):
        assert node in diagram
    assert "recover -.-> dispatch" in diagram and "monitor -.-> recover" in diagram
