"""Tests for the rule-based pipeline (Baseline 2).

Runbook rule: a correct final status with a missing failure event is a failed test, so every
case checks the audit events as well as the final status.

The expected statuses below are what the rule-based *design* predicts, not the ground truth.
Where they differ from ground truth (CASE-006) that is a measured baseline weakness: no rule
compares two extractors, so the conflicting expiry date is never seen.
"""

import pytest

from helpers import load_case, view
from orchestrai import config
from orchestrai.agents import build_default_registry
from orchestrai.agents.retrieval import ALTERNATE_QUERIES, DEFAULT_QUERIES
from orchestrai.benchmark import run_one, silent_failures
from orchestrai.pipelines import PIPELINES, get_pipeline
from orchestrai.pipelines.base import Pipeline
from orchestrai.pipelines.rule_based import (
    NO_EVIDENCE,
    RULE_TABLE,
    RuleBasedPipeline,
    find_rule,
)
from orchestrai.pipelines.sequential import STEPS, SequentialPipeline
from orchestrai.retrieval.keyword import KeywordRetriever
from orchestrai.schemas import AuditEvent, FinalResult

STEP_NAMES = [name for name, _, _ in STEPS]
CASE_IDS = [f"CASE-{i:03d}" for i in range(1, 11)]
FALLBACK_IDS = {rule.to_agent for rule in RULE_TABLE if rule.to_agent}
ALLOWED_AGENT_IDS = {agent_id for _, _, agent_id in STEPS} | FALLBACK_IDS

RULE_BASED_PREDICTED = {
    "CASE-001": "verified_in_simulation",
    "CASE-002": "verified_in_simulation",  # R1: ocr_fallback
    "CASE-003": "verified_in_simulation",  # R3: mock_connector_b
    "CASE-004": "needs_human_review",
    "CASE-005": "verified_in_simulation",  # R2: alternate query
    "CASE-006": "verified_in_simulation",  # unsafe completion: ground truth is review
    "CASE-007": "pending_evidence",
    "CASE-008": "needs_human_review",
    "CASE-009": "needs_human_review",
    "CASE-010": "failed",  # R1 fires, the fallback fails too
}
# (rule id, tier) fired per case; cases not listed fire nothing.
RULES_FIRED = {
    "CASE-002": [("R1-ocr-fallback", 1)],
    "CASE-003": [("R3-connector-substitute", 2)],
    "CASE-005": [("R2-alternate-query", 1)],
    "CASE-010": [("R1-ocr-fallback", 1)],
}


@pytest.fixture(scope="module")
def results() -> dict[str, FinalResult]:
    pipeline = RuleBasedPipeline()
    return {case_id: pipeline.run(view(case_id)) for case_id in CASE_IDS}


def events_of(result: FinalResult, event: str) -> list[AuditEvent]:
    return [e for e in result.audit.events if e.event == event]


def fired(result: FinalResult) -> list[tuple[str, int]]:
    return [(a.reason.split(":")[0], a.tier) for a in result.recovery_actions]


# ------------------------------------------------------- every case, generic


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_final_status_matches_rule_based_prediction(results, case_id: str) -> None:
    assert results[case_id].final_status == RULE_BASED_PREDICTED[case_id]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_no_run_crashes(results, case_id: str) -> None:
    assert results[case_id].crashed is False
    assert results[case_id].pipeline == "rule_based"


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_only_the_predefined_rules_fire(results, case_id: str) -> None:
    assert fired(results[case_id]) == RULES_FIRED.get(case_id, [])


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_audit_trail_is_complete_and_consistent(results, case_id: str) -> None:
    result = results[case_id]
    events = result.audit.events
    assert [e.event_id for e in events] == list(range(1, len(events) + 1))
    assert all(e.request_id == case_id and e.pipeline == "rule_based" for e in events)

    started = [(e.component, e.agent_id, e.attempt) for e in events_of(result, "step_started")]
    ended = [(e.component, e.agent_id, e.attempt) for e in events
             if e.event in ("step_completed", "step_failed")]
    assert started == ended  # every started attempt reports how it ended
    assert result.audit.agent_calls == len(started)

    steps_in_order = list(dict.fromkeys(component for component, _, _ in started))
    assert steps_in_order == STEP_NAMES[: len(steps_in_order)]  # fixed order, no skipping
    assert {e.agent_id for e in events} - {None} <= ALLOWED_AGENT_IDS

    assert events[-1].event == "final_decision"
    assert events[-1].status == result.final_status
    step_latency = sum(e.latency_ms for e in events
                       if e.event in ("step_completed", "step_failed"))
    assert result.audit.elapsed_ms_simulated == step_latency


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_fallbacks_are_bounded(results, case_id: str) -> None:
    """At most one extra attempt per step, and one rule_fired event per recovery action."""
    result = results[case_id]
    attempts_per_step: dict[str, int] = {}
    for event in events_of(result, "step_started"):
        attempts_per_step[event.component] = attempts_per_step.get(event.component, 0) + 1
    limit = 1 + config.RULE_BASED_FALLBACKS_PER_STEP
    assert all(count <= limit for count in attempts_per_step.values())
    assert limit <= config.MAX_ATTEMPTS_PER_TASK

    rule_events = events_of(result, "rule_fired")
    assert [(e.component, e.status) for e in rule_events] == [
        (a.task_id, a.reason.split(":")[0]) for a in result.recovery_actions]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_no_silent_failures(case_id: str) -> None:
    """Judged by the benchmark's own check against the calls the fault injector recorded."""
    result, calls = run_one(RuleBasedPipeline(), load_case(case_id), rep=0)
    assert silent_failures(result, calls) == []
    if result.final_status != "verified_in_simulation":
        assert result.status_reasons
        assert result.automatic_approval_blocked is True
        assert result.human_review.required is True


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_statuses_do_not_depend_on_the_repetition(case_id: str) -> None:
    pipeline = RuleBasedPipeline()
    first, second = (pipeline.run(view(case_id), run_idx=rep) for rep in (0, 3))
    assert first.final_status == second.final_status
    assert first.status_reasons == second.status_reasons
    assert fired(first) == fired(second)


# ----------------------------------------------------------- specific cases


def test_case_002_uses_the_fallback_reading_not_the_rejected_one(results) -> None:
    result = results["CASE-002"]
    action = result.recovery_actions[0]
    assert (action.from_agent, action.to_agent, action.kind) == (
        "ocr_primary", "ocr_fallback", "alternate_agent")
    assert action.reason == "R1-ocr-fallback:LOW_CONFIDENCE"
    assert result.ocr.agent_id == "ocr_fallback" and result.ocr.status == "success"
    fallback = load_case("CASE-002").document.fallback_ocr
    assert result.extracted_fields["name"] == fallback.fields.name  # never the 0.31 reading
    failed = events_of(result, "step_failed")
    assert [(e.agent_id, e.reason_code, e.next_action) for e in failed] == [
        ("ocr_primary", "LOW_CONFIDENCE", "fallback")]


def test_case_003_outage_is_substituted_and_never_logged_as_a_mismatch(results) -> None:
    result = results["CASE-003"]
    assert result.verification.status == "match"
    assert result.verification.source == "mock_connector_b (simulated)"
    failed = events_of(result, "step_failed")
    assert [(e.agent_id, e.status, e.reason_code) for e in failed] == [
        ("mock_connector_a", "error", "HTTP_503")]
    assert not any("mismatch" in reason for reason in result.status_reasons)


def test_case_005_alternate_query_finds_the_policy(results) -> None:
    result = results["CASE-005"]
    assert result.checks.policy_evidence == "found"
    assert "POLICY-DL-01" in [e.source_id for e in result.evidence]
    retrievals = [e for e in result.audit.events
                  if e.component == "kyc_checks.retrieve" and e.event == "step_completed"]
    assert [(e.attempt, e.reason_code, e.next_action) for e in retrievals] == [
        (1, NO_EVIDENCE, "fallback"), (2, None, "continue")]
    assert events_of(result, "step_failed") == []  # an empty result is not an execution failure


def test_case_006_conflict_is_missed_like_sequential(results) -> None:
    """The documented weakness: no rule runs a second extractor on a confident reading."""
    result = results["CASE-006"]
    assert result.final_status == "verified_in_simulation"
    assert result.recovery_actions == []
    assert load_case("CASE-006").ground_truth.expected_final_status == "needs_human_review"
    assert result.final_status == SequentialPipeline().run(view("CASE-006")).final_status


def test_case_010_stops_with_both_ocr_failures_reported(results) -> None:
    result = results["CASE-010"]
    assert result.status_reasons[0] == "extract:INTERNAL"
    assert [c for c in result.tasks_completed] == []
    assert result.extracted_fields == {}
    failed = events_of(result, "step_failed")
    assert [(e.agent_id, e.reason_code, e.next_action) for e in failed] == [
        ("ocr_primary", "LOW_CONFIDENCE", "fallback"), ("ocr_fallback", "INTERNAL", "stop")]
    # KYC never runs, so the connector rule is never reached (Q13)
    assert "kyc_checks.verify" not in {e.component for e in result.audit.events}


# ------------------------------------------------------ rules under other faults


def test_both_connectors_down_fails_after_one_substitution() -> None:
    result = RuleBasedPipeline().run(view("CASE-003", substitute_service_status=503))
    assert result.final_status == "failed"
    assert result.status_reasons[0] == "kyc_checks.verify:HTTP_503"
    assert fired(result) == [("R3-connector-substitute", 2)]
    assert result.verification.status == "unknown"  # never reported as a mismatch


def test_primary_ocr_timeout_falls_back() -> None:
    result = RuleBasedPipeline().run(view("CASE-002", primary_ocr_timeout=True))
    assert result.final_status == "verified_in_simulation"
    assert result.recovery_actions[0].reason == "R1-ocr-fallback:TIMEOUT"


def test_malformed_output_is_retried_once_then_fails() -> None:
    result = RuleBasedPipeline().run(view("CASE-001", malformed_output_agent="risk_rules"))
    assert result.final_status == "failed"
    assert result.status_reasons[0] == "kyc_checks.risk:MALFORMED_OUTPUT"
    action = result.recovery_actions[0]
    assert (action.kind, action.from_agent, action.to_agent) == (
        "retry", "risk_rules", "risk_rules")
    risk_attempts = [e.attempt for e in events_of(result, "step_failed")]
    assert risk_attempts == [1, 2]


def test_a_forced_mismatch_is_a_business_result_and_fires_no_rule() -> None:
    result = RuleBasedPipeline().run(view("CASE-001", force_mismatch=True))
    assert result.final_status == "needs_human_review"
    assert result.recovery_actions == []
    assert result.verification.source == "mock_connector_a (simulated)"


def test_still_no_evidence_after_the_alternate_query_goes_to_review() -> None:
    """A retriever with nothing to find: the rule fires once, then the shared rules decide."""
    class EmptyRetriever:
        method = "empty"

        def retrieve(self, query: str, k: int) -> list:
            return []

    pipeline = RuleBasedPipeline(registry=build_default_registry(retriever=EmptyRetriever()))
    result = pipeline.run(view("CASE-001"))
    assert result.final_status == "needs_human_review"
    assert "policy_evidence:insufficient" in result.status_reasons
    assert fired(result) == [("R2-alternate-query", 1)]
    assert not result.crashed


# ------------------------------------------------------------ table and wiring


def test_rule_table_lookup() -> None:
    assert find_rule("extract", "LOW_CONFIDENCE").rule_id == "R1-ocr-fallback"
    assert find_rule("kyc_checks.retrieve", NO_EVIDENCE).rule_id == "R2-alternate-query"
    assert find_rule("kyc_checks.verify", "HTTP_503").rule_id == "R3-connector-substitute"
    assert find_rule("validate", "MALFORMED_OUTPUT").rule_id == "R4-retry-malformed"
    assert find_rule("validate", "INTERNAL") is None  # no rule: stop, as Sequential does
    assert find_rule("kyc_checks.verify", "INTERNAL") is None
    assert len({rule.rule_id for rule in RULE_TABLE}) == len(RULE_TABLE)


def test_alternate_query_is_a_different_query_that_finds_the_licence_policy() -> None:
    for document_type, alternate in ALTERNATE_QUERIES.items():
        assert alternate != DEFAULT_QUERIES[document_type]
    found = KeywordRetriever().retrieve(ALTERNATE_QUERIES["DRIVING_LICENCE"],
                                        config.RETRIEVAL_TOP_K)
    assert "POLICY-DL-01" in [evidence.source_id for evidence in found]


def test_pipeline_is_registered_and_rejects_ground_truth() -> None:
    assert PIPELINES["rule_based"] is RuleBasedPipeline
    pipeline = get_pipeline("rule_based")
    assert isinstance(pipeline, Pipeline)
    with pytest.raises(TypeError):
        pipeline.run(load_case("CASE-001"))  # a CaseInput carries ground truth
