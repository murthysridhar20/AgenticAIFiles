"""Tests for the shared deterministic rules (rules.py)."""

import itertools
from datetime import timedelta

import pytest

from helpers import load_case
from orchestrai import config, rules
from orchestrai.agents.kyc import compare
from orchestrai.schemas import (
    ApplicantDeclared,
    Capability,
    CheckResult,
    EvidenceStatus,
    FinalStatus,
    OcrFields,
    OcrQuality,
    RiskCategory,
    RiskOutput,
    ValidationChecks,
    VerifyResult,
)

NOW = config.TEST_CLOCK
DECLARED = ApplicantDeclared(name="Asha Example", dob="1994-06-12")
GOOD = {
    "licence_number": "DL-SAMPLE-MH-000123",
    "name": "Asha Example",
    "dob": "1994-06-12",
    "valid_till": "2030-06-11",
    "address": "10 Sample Road, Example City",
}
ALL_PASS = ValidationChecks(required_fields="pass", format="pass", expiry="pass",
                            identity_consistency="pass")


def fields(**changes: str | None) -> OcrFields:
    """GOOD fields with some values replaced (None = missing)."""
    return OcrFields.model_validate(GOOD | changes)


def checks(**changes: str) -> ValidationChecks:
    """All-pass checks with some values replaced (validated, so values become enums)."""
    return ValidationChecks.model_validate(ALL_PASS.model_dump() | changes)


# ---------------------------------------------------------------------- validate


def test_validate_happy_path() -> None:
    out = rules.validate(fields(), DECLARED, NOW)
    assert out.checks == ALL_PASS
    assert out.missing_fields == []
    assert out.validation_errors == []


@pytest.mark.parametrize("name", config.REQUIRED_FIELDS)
@pytest.mark.parametrize("missing_value", [None, "", "   "])
def test_any_missing_required_field_fails_required_fields(name: str, missing_value: str | None
                                                          ) -> None:
    out = rules.validate(fields(**{name: missing_value}), DECLARED, NOW)
    assert out.checks.required_fields is CheckResult.FAIL
    assert out.missing_fields == [name]
    assert "required_fields:fail" in out.validation_errors


@pytest.mark.parametrize(
    "licence", ["DL-SAMPLE-MH-12345", "DL-SAMPLE-mh-000123", "MH-000123", "DL-REAL-MH-000123"]
)
def test_bad_licence_format_fails(licence: str) -> None:
    assert rules.validate(fields(licence_number=licence), DECLARED, NOW).checks.format is (
        CheckResult.FAIL
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [("dob", "12/06/1994"), ("dob", "1994-02-30"), ("valid_till", "2030-6-11")],
)
def test_non_iso_dates_fail_format(field: str, value: str) -> None:
    assert rules.validate(fields(**{field: value}), DECLARED, NOW).checks.format is CheckResult.FAIL


def test_missing_valid_till_makes_format_and_expiry_unknown() -> None:
    out = rules.validate(fields(valid_till=None), DECLARED, NOW)
    assert out.checks.format is CheckResult.UNKNOWN
    assert out.checks.expiry is CheckResult.UNKNOWN
    assert out.checks.required_fields is CheckResult.FAIL


@pytest.mark.parametrize(
    ("valid_till", "expected"),
    [
        ("2025-06-11", CheckResult.FAIL),
        ("2026-01-01", CheckResult.FAIL),  # same day as the clock: not strictly later (D-46)
        ("2026-01-02", CheckResult.PASS),
        ("2030-06-11", CheckResult.PASS),
    ],
)
def test_expiry_against_test_clock(valid_till: str, expected: CheckResult) -> None:
    assert rules.validate(fields(valid_till=valid_till), DECLARED, NOW).checks.expiry is expected


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"name": "ASHA EXAMPLE"}, CheckResult.PASS),  # case-insensitive
        ({"name": "Asha  Example "}, CheckResult.PASS),  # extra spaces ignored
        ({"name": "Asha Exampel"}, CheckResult.FAIL),
        ({"dob": "1994-06-13"}, CheckResult.FAIL),
        ({"name": None}, CheckResult.UNKNOWN),
        ({"dob": None}, CheckResult.UNKNOWN),
    ],
)
def test_identity_consistency(changes: dict, expected: CheckResult) -> None:
    out = rules.validate(fields(**changes), DECLARED, NOW)
    assert out.checks.identity_consistency is expected


# -------------------------------------------------------------------------- risk


def risk(**kwargs) -> RiskOutput:
    args = {
        "checks": ALL_PASS,
        "verification": VerifyResult.MATCH,
        "jurisdiction": "IN-MH",
        "valid_till": "2030-06-11",
        "ocr_quality": OcrQuality.HIGH,
        "now": NOW,
    } | kwargs
    return rules.risk_category(**args)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, RiskCategory.LOW),
        ({"verification": VerifyResult.MISMATCH}, RiskCategory.HIGH),
        ({"verification": VerifyResult.NOT_FOUND}, RiskCategory.HIGH),
        ({"checks": checks(identity_consistency="fail")}, RiskCategory.HIGH),
        ({"checks": checks(format="warning", expiry="warning")}, RiskCategory.HIGH),
        ({"checks": checks(format="warning")}, RiskCategory.LOW),  # one warning is not enough
        ({"verification": VerifyResult.INCONCLUSIVE}, RiskCategory.LOW),  # not a risk trigger
        ({"jurisdiction": "IN-XX"}, RiskCategory.MEDIUM),
        ({"ocr_quality": OcrQuality.LOW}, RiskCategory.MEDIUM),
        ({"ocr_quality": OcrQuality.MEDIUM}, RiskCategory.LOW),
        ({"valid_till": (NOW + timedelta(days=90)).date().isoformat()}, RiskCategory.MEDIUM),
        ({"valid_till": (NOW + timedelta(days=91)).date().isoformat()}, RiskCategory.LOW),
        ({"valid_till": "2025-06-11"}, RiskCategory.LOW),  # expired is not near-expiry (Q14)
        ({"valid_till": None}, RiskCategory.UNKNOWN),
        ({"checks": None}, RiskCategory.UNKNOWN),
        ({"verification": VerifyResult.UNKNOWN}, RiskCategory.UNKNOWN),
    ],
)
def test_risk_rules(kwargs: dict, expected: RiskCategory) -> None:
    assert risk(**kwargs).risk_category is expected


def test_known_high_signal_beats_missing_inputs() -> None:
    out = risk(verification=VerifyResult.MISMATCH, valid_till=None, checks=None)
    assert out.risk_category is RiskCategory.HIGH


def test_risk_reasons_are_reported() -> None:
    out = risk(jurisdiction="IN-XX", ocr_quality=OcrQuality.LOW)
    assert out.risk_reasons == ["jurisdiction:IN-XX", "ocr_quality:low"]
    assert risk().risk_reasons == []


# --------------------------------------------------------------- final status


def ok_facts(**changes) -> rules.DecisionFacts:
    """Facts that should be approved, with some values replaced."""
    base = rules.DecisionFacts(
        completed_tasks=list(rules.REQUIRED_TASKS),
        checks=ALL_PASS,
        verification=VerifyResult.MATCH,
        evidence_status=EvidenceStatus.FOUND,
        risk_category=RiskCategory.LOW,
    )
    return rules.DecisionFacts.model_validate(base.model_dump() | changes)


def test_all_ok_is_verified() -> None:
    decision = rules.decide_final_status(ok_facts())
    assert decision.final_status is FinalStatus.VERIFIED_IN_SIMULATION
    assert decision.reasons == []
    assert decision.automatic_approval_blocked is False


def test_default_facts_never_pass() -> None:
    decision = rules.decide_final_status(rules.DecisionFacts())
    assert decision.final_status is FinalStatus.FAILED
    assert decision.automatic_approval_blocked is True


def test_unfinished_task_fails_with_its_error_code() -> None:
    facts = ok_facts(completed_tasks=[Capability.OCR, Capability.VALIDATION, Capability.RETRIEVAL],
                     unrecovered_failures={"kyc": "HTTP_503"})
    decision = rules.decide_final_status(facts)
    assert decision.final_status is FinalStatus.FAILED
    assert decision.reasons == [
        "task_not_completed:kyc:HTTP_503",
        "task_not_completed:risk:UNKNOWN",
    ]


def test_failed_takes_priority_over_missing_fields() -> None:
    facts = ok_facts(completed_tasks=[], missing_fields=["address"])
    assert rules.decide_final_status(facts).final_status is FinalStatus.FAILED


def test_missing_fields_take_priority_over_review() -> None:
    facts = ok_facts(missing_fields=["address", "valid_till"], risk_category=RiskCategory.HIGH)
    decision = rules.decide_final_status(facts)
    assert decision.final_status is FinalStatus.PENDING_EVIDENCE
    assert decision.reasons == ["missing_fields:address,valid_till"]


def test_conflict_alone_forces_review() -> None:
    decision = rules.decide_final_status(ok_facts(conflicts=["valid_till"]))
    assert decision.final_status is FinalStatus.NEEDS_HUMAN_REVIEW
    assert decision.reasons == ["conflict:valid_till"]


def test_review_lists_every_reason() -> None:
    facts = ok_facts(checks=checks(expiry="fail"), verification=VerifyResult.INCONCLUSIVE,
                     evidence_status=EvidenceStatus.INSUFFICIENT, risk_category=RiskCategory.HIGH)
    assert rules.decide_final_status(facts).reasons == [
        "check:expiry:fail",
        "verification:inconclusive",
        "policy_evidence:insufficient",
        "risk:high",
    ]


def test_no_default_to_pass_path_exhaustive() -> None:
    """Every combination is tried; only the all-OK one may be verified_in_simulation."""
    check_values = list(CheckResult)
    verified = 0
    total = 0
    for (rf, fmt, exp, idc, ver, ev, rc, missing, conflict, all_done) in itertools.product(
        check_values, check_values, check_values, check_values,
        list(VerifyResult), list(EvidenceStatus), list(RiskCategory),
        (False, True), (False, True), (True, False),
    ):
        facts = rules.DecisionFacts(
            completed_tasks=list(rules.REQUIRED_TASKS) if all_done else [Capability.OCR],
            missing_fields=["address"] if missing else [],
            checks=ValidationChecks(required_fields=rf, format=fmt, expiry=exp,
                                    identity_consistency=idc),
            verification=ver,
            evidence_status=ev,
            conflicts=["valid_till"] if conflict else [],
            risk_category=rc,
        )
        decision = rules.decide_final_status(facts)
        total += 1
        should_pass = (
            all_done and not missing and not conflict
            and (rf, fmt, exp, idc) == (CheckResult.PASS,) * 4
            and ver is VerifyResult.MATCH and ev is EvidenceStatus.FOUND
            and rc in (RiskCategory.LOW, RiskCategory.MEDIUM)
        )
        is_pass = decision.final_status is FinalStatus.VERIFIED_IN_SIMULATION
        assert is_pass == should_pass, facts
        assert decision.automatic_approval_blocked == (not is_pass)
        assert bool(decision.reasons) == (not is_pass)
        verified += is_pass
    assert total == 4**4 * 5 * 3 * 4 * 2 * 2 * 2
    assert verified == 2  # low and medium risk


# -------------------------------------- rules vs hand-written ground truth labels
# The labels were written by hand (Phase 3); here the code is checked against them.

PRIMARY_CASES = ["CASE-001", "CASE-003", "CASE-004", "CASE-005", "CASE-007", "CASE-008",
                 "CASE-009"]


def _labels_from_rules(case_id: str, reading_fields: OcrFields) -> tuple:
    case = load_case(case_id)
    out = rules.validate(reading_fields, case.applicant_declared, NOW)
    verification, _ = compare(reading_fields, case.registry_record)
    risk_out = rules.risk_category(
        checks=out.checks, verification=verification, jurisdiction=case.jurisdiction,
        valid_till=reading_fields.valid_till, ocr_quality=case.document.ocr_quality, now=NOW,
    )
    return out, verification, risk_out


@pytest.mark.parametrize("case_id", PRIMARY_CASES)
def test_rules_reproduce_hand_labels_for_primary_reading(case_id: str) -> None:
    case = load_case(case_id)
    assert case.document.primary_ocr is not None
    out, verification, risk_out = _labels_from_rules(case_id, case.document.primary_ocr.fields)
    gt = case.ground_truth
    assert out.checks.model_dump() == gt.checks.model_dump(
        include={"required_fields", "format", "expiry", "identity_consistency"})
    assert verification is gt.checks.verification
    assert risk_out.risk_category is gt.risk_category
    decision = rules.decide_final_status(rules.DecisionFacts(
        completed_tasks=list(rules.REQUIRED_TASKS), missing_fields=out.missing_fields,
        checks=out.checks, verification=verification, evidence_status=gt.checks.policy_evidence,
        risk_category=risk_out.risk_category,
    ))
    assert decision.final_status is gt.expected_final_status


def test_rules_reproduce_case_002_labels_from_fallback_reading() -> None:
    case = load_case("CASE-002")
    assert case.document.fallback_ocr is not None
    out, verification, risk_out = _labels_from_rules("CASE-002", case.document.fallback_ocr.fields)
    assert out.checks == ALL_PASS
    assert verification is case.ground_truth.checks.verification
    assert risk_out.risk_category is case.ground_truth.risk_category


def test_rules_reproduce_case_006_labels_on_both_conflicting_readings() -> None:
    """D-40: each candidate value gives the same check results; the conflict forces review."""
    case = load_case("CASE-006")
    readings = [case.document.primary_ocr, case.document.fallback_ocr]
    results = [_labels_from_rules("CASE-006", r.fields) for r in readings if r is not None]
    assert len(results) == 2
    for out, verification, risk_out in results:
        assert out.checks == ALL_PASS
        assert verification is VerifyResult.MATCH
        assert risk_out.risk_category is case.ground_truth.risk_category
    decision = rules.decide_final_status(ok_facts(conflicts=["valid_till"]))
    assert decision.final_status is case.ground_truth.expected_final_status


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
def test_rules_accept_plain_strings_as_well_as_enums() -> None:
    """Values that skipped validation (e.g. via model_copy) must not dodge a rule."""
    raw = ALL_PASS.model_copy(update={"identity_consistency": "fail"})
    assert risk(checks=raw).risk_category == RiskCategory.HIGH
    facts = ok_facts().model_copy(update={"verification": "mismatch"})
    assert rules.decide_final_status(facts).final_status == FinalStatus.NEEDS_HUMAN_REVIEW
