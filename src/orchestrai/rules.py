"""Deterministic validation, risk and final-status rules shared by all pipelines.

This module is the only place where pass/fail, risk and the final status are decided.
Pipelines differ in orchestration, never in these rules (project rule 8). No LLM is involved
(rule 3), and nothing here defaults to a pass (rule 4). The logic follows docs/pseudocode.md
sections 2 and 3; the risk rules are illustrative samples, not real underwriting policy.
"""

import re
from datetime import date, datetime

from pydantic import Field

from orchestrai import config
from orchestrai.clock import ensure_utc
from orchestrai.schemas import (
    ApplicantDeclared,
    Capability,
    CheckResult,
    DocumentChecks,
    DocumentValidationOutput,
    EvidenceStatus,
    ExecStatus,
    FinalStatus,
    OcrFields,
    OcrQuality,
    RiskCategory,
    RiskOutput,
    StrictModel,
    ValidationChecks,
    ValidationOutput,
    VerifyResult,
)

# Tasks that must complete before a case can be decided (synthesis is the step deciding).
REQUIRED_TASKS: tuple[Capability, ...] = (
    Capability.OCR,
    Capability.VALIDATION,
    Capability.RETRIEVAL,
    Capability.KYC,
    Capability.RISK,
)

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _present(value: str | None) -> bool:
    return value is not None and value.strip() != ""


def _parse_iso_date(value: str | None) -> date | None:
    """Return the date for a strict ``YYYY-MM-DD`` string, else None."""
    if value is None or not _ISO_DATE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _normalise_name(name: str) -> str:
    return " ".join(name.split()).casefold()


# ------------------------------------------------------------------ validation


def _format_check(fields: OcrFields) -> CheckResult:
    inputs = (fields.licence_number, fields.dob, fields.valid_till)
    if not all(_present(v) for v in inputs):
        return CheckResult.UNKNOWN
    assert fields.licence_number is not None  # for the type checker; guarded above
    if not re.fullmatch(config.LICENCE_REGEX, fields.licence_number):
        return CheckResult.FAIL
    if _parse_iso_date(fields.dob) is None or _parse_iso_date(fields.valid_till) is None:
        return CheckResult.FAIL
    return CheckResult.PASS


def _expiry_check(valid_till: str | None, today: date) -> CheckResult:
    expiry = _parse_iso_date(valid_till)
    if expiry is None:
        return CheckResult.UNKNOWN
    return CheckResult.PASS if expiry > today else CheckResult.FAIL


def _identity_check(fields: OcrFields, declared: ApplicantDeclared) -> CheckResult:
    if not (_present(fields.name) and _present(fields.dob)):
        return CheckResult.UNKNOWN
    assert fields.name is not None and fields.dob is not None
    same_name = _normalise_name(fields.name) == _normalise_name(declared.name)
    same_dob = fields.dob.strip() == declared.dob
    return CheckResult.PASS if same_name and same_dob else CheckResult.FAIL


def validate(fields: OcrFields, declared: ApplicantDeclared, now: datetime) -> ValidationOutput:
    """Run the four validation checks on extracted fields.

    A check whose inputs are missing reports ``unknown`` rather than ``fail`` (D-26); both
    block automatic approval. ``validation_errors`` lists every non-pass check as
    ``"<check>:<result>"``.
    """
    today = ensure_utc(now).date()
    missing = [name for name in config.REQUIRED_FIELDS if not _present(getattr(fields, name))]
    checks = ValidationChecks(
        required_fields=CheckResult.FAIL if missing else CheckResult.PASS,
        format=_format_check(fields),
        expiry=_expiry_check(fields.valid_till, today),
        identity_consistency=_identity_check(fields, declared),
    )
    errors = [
        f"{name}:{result}"
        for name, result in checks.model_dump().items()
        if result != CheckResult.PASS
    ]
    return ValidationOutput(checks=checks, validation_errors=errors, missing_fields=missing)


# ------------------------------------------------------------------------ risk


def risk_category(
    *,
    checks: ValidationChecks | None,
    verification: VerifyResult,
    jurisdiction: str,
    valid_till: str | None,
    ocr_quality: OcrQuality,
    now: datetime,
) -> RiskOutput:
    """Apply the sample risk rules. Precedence: high > unknown > medium > low (D-25).

    A known high signal is reported even when other inputs are missing; missing inputs
    (no checks, unknown verification, unreadable expiry date) never produce ``low``.
    """
    reasons: list[str] = []
    if verification in (VerifyResult.MISMATCH, VerifyResult.NOT_FOUND):
        reasons.append(f"verification:{verification}")
    if checks is not None:
        if checks.identity_consistency == CheckResult.FAIL:
            reasons.append("identity_consistency:fail")
        warnings = sum(1 for v in checks.model_dump().values() if v == CheckResult.WARNING)
        if warnings >= 2:
            reasons.append(f"warnings:{warnings}")
    if reasons:
        return RiskOutput(risk_category=RiskCategory.HIGH, risk_reasons=reasons)

    expiry = _parse_iso_date(valid_till)
    missing: list[str] = []
    if checks is None:
        missing.append("checks")
    if verification == VerifyResult.UNKNOWN:
        missing.append("verification")
    if expiry is None:
        missing.append("valid_till")
    if missing:
        return RiskOutput(
            risk_category=RiskCategory.UNKNOWN,
            risk_reasons=[f"missing_input:{name}" for name in missing],
        )

    if jurisdiction in config.HIGH_RISK_JURISDICTIONS:
        reasons.append(f"jurisdiction:{jurisdiction}")
    days_left = (expiry - ensure_utc(now).date()).days
    if 0 < days_left <= config.NEAR_EXPIRY_DAYS:
        reasons.append(f"near_expiry:{days_left}d")
    if ocr_quality == OcrQuality.LOW:
        reasons.append("ocr_quality:low")
    if reasons:
        return RiskOutput(risk_category=RiskCategory.MEDIUM, risk_reasons=reasons)
    return RiskOutput(risk_category=RiskCategory.LOW, risk_reasons=[])


# --------------------------------------------------------------- final status


def _unknown_checks() -> ValidationChecks:
    return ValidationChecks(
        required_fields=CheckResult.UNKNOWN,
        format=CheckResult.UNKNOWN,
        expiry=CheckResult.UNKNOWN,
        identity_consistency=CheckResult.UNKNOWN,
    )


class DecisionFacts(StrictModel):
    """Everything decide_final_status looks at. Every default is the *unsafe-to-approve* value."""

    required_tasks: list[Capability] = Field(default_factory=lambda: list(REQUIRED_TASKS))
    completed_tasks: list[Capability] = Field(default_factory=list)
    unrecovered_failures: dict[str, str] = Field(default_factory=dict)  # task -> error code
    missing_fields: list[str] = Field(default_factory=list)
    checks: ValidationChecks = Field(default_factory=_unknown_checks)
    verification: VerifyResult = VerifyResult.UNKNOWN
    evidence_status: EvidenceStatus = EvidenceStatus.UNKNOWN
    conflicts: list[str] = Field(default_factory=list)  # field names with conflicting values
    risk_category: RiskCategory = RiskCategory.UNKNOWN


class Decision(StrictModel):
    """Outcome of decide_final_status."""

    final_status: FinalStatus
    reasons: list[str]
    automatic_approval_blocked: bool


_NOT_OK_CHECKS = frozenset({CheckResult.FAIL, CheckResult.UNKNOWN, CheckResult.WARNING})
_APPROVABLE_RISK = frozenset({RiskCategory.LOW, RiskCategory.MEDIUM})


def decide_final_status(facts: DecisionFacts) -> Decision:
    """Decide the final status. Rules are checked in order; the first match wins.

    1. A required task never completed -> ``failed``.
    2. Required fields missing -> ``pending_evidence``.
    3. Any check not passed, verification not a match, evidence not found, an unresolved
       conflict, or high/unknown risk -> ``needs_human_review``.
    4. Positive proof of all of the above -> ``verified_in_simulation``.

    There is no default-to-pass path: step 4 re-checks every condition explicitly.
    """
    reasons = [
        f"task_not_completed:{task}:{facts.unrecovered_failures.get(task, 'UNKNOWN')}"
        for task in facts.required_tasks
        if task not in facts.completed_tasks
    ]
    if reasons:
        return Decision(final_status=FinalStatus.FAILED, reasons=reasons,
                        automatic_approval_blocked=True)

    if facts.missing_fields:
        return Decision(
            final_status=FinalStatus.PENDING_EVIDENCE,
            reasons=["missing_fields:" + ",".join(facts.missing_fields)],
            automatic_approval_blocked=True,
        )

    for name, value in facts.checks.model_dump().items():
        if value in _NOT_OK_CHECKS:
            reasons.append(f"check:{name}:{value}")
    if facts.verification != VerifyResult.MATCH:
        reasons.append(f"verification:{facts.verification}")
    if facts.evidence_status != EvidenceStatus.FOUND:
        reasons.append(f"policy_evidence:{facts.evidence_status}")
    if facts.conflicts:
        reasons.append("conflict:" + ",".join(facts.conflicts))
    if facts.risk_category not in _APPROVABLE_RISK:
        reasons.append(f"risk:{facts.risk_category}")
    if reasons:
        return Decision(final_status=FinalStatus.NEEDS_HUMAN_REVIEW, reasons=reasons,
                        automatic_approval_blocked=True)

    positively_ok = (
        all(v == CheckResult.PASS for v in facts.checks.model_dump().values())
        and facts.verification == VerifyResult.MATCH
        and facts.evidence_status == EvidenceStatus.FOUND
        and not facts.conflicts
        and facts.risk_category in _APPROVABLE_RISK
        and not facts.missing_fields
    )
    if not positively_ok:  # unreachable with the enums above; kept so a future edit cannot pass
        return Decision(final_status=FinalStatus.NEEDS_HUMAN_REVIEW,
                        reasons=["decision:unrecognised_state"], automatic_approval_blocked=True)
    return Decision(final_status=FinalStatus.VERIFIED_IN_SIMULATION, reasons=[],
                    automatic_approval_blocked=False)


# ----------------------------------------------- Baseline 1: OCR -> validation only
# Baseline 1 checks the document alone (no applicant form, registry, policy or risk).
# It reuses the helpers above and adds the future-DOB check ported from the second
# intern's validator, using the fixed clock instead of today's date.


def _licence_format_check(licence_number: str | None) -> CheckResult:
    if not _present(licence_number):
        return CheckResult.UNKNOWN
    assert licence_number is not None
    ok = re.fullmatch(config.LICENCE_REGEX, licence_number.strip())
    return CheckResult.PASS if ok else CheckResult.FAIL


def _date_format_check(fields: OcrFields) -> CheckResult:
    present = [v for v in (fields.dob, fields.valid_till) if _present(v)]
    if any(_parse_iso_date(v.strip()) is None for v in present if v is not None):
        return CheckResult.FAIL
    return CheckResult.PASS if len(present) == 2 else CheckResult.UNKNOWN


def _dob_not_future_check(dob: str | None, today: date) -> CheckResult:
    parsed = _parse_iso_date(dob.strip()) if dob is not None else None
    if parsed is None:
        return CheckResult.UNKNOWN
    return CheckResult.FAIL if parsed > today else CheckResult.PASS


def validate_document(fields: OcrFields, now: datetime) -> DocumentValidationOutput:
    """Run the five Baseline 1 checks on extracted licence fields.

    A check whose inputs are missing or unreadable reports ``unknown`` (never ``pass``).
    """
    today = ensure_utc(now).date()
    missing = [name for name in config.REQUIRED_FIELDS if not _present(getattr(fields, name))]
    valid_till = fields.valid_till.strip() if fields.valid_till is not None else None
    checks = DocumentChecks(
        required_fields=CheckResult.FAIL if missing else CheckResult.PASS,
        licence_format=_licence_format_check(fields.licence_number),
        date_format=_date_format_check(fields),
        dob_not_future=_dob_not_future_check(fields.dob, today),
        expiry=_expiry_check(valid_till, today),
    )
    errors = [
        f"{name}:{result}"
        for name, result in checks.model_dump().items()
        if result != CheckResult.PASS
    ]
    return DocumentValidationOutput(checks=checks, validation_errors=errors, missing_fields=missing)


def _unknown_document_checks() -> DocumentChecks:
    return DocumentChecks(
        required_fields=CheckResult.UNKNOWN,
        licence_format=CheckResult.UNKNOWN,
        date_format=CheckResult.UNKNOWN,
        dob_not_future=CheckResult.UNKNOWN,
        expiry=CheckResult.UNKNOWN,
    )


class Baseline1Facts(StrictModel):
    """What decide_baseline1_status looks at. Defaults are the unsafe-to-approve values."""

    ocr_status: ExecStatus | None = None  # None: OCR never ran
    ocr_error_code: str | None = None
    validation_completed: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    checks: DocumentChecks = Field(default_factory=_unknown_document_checks)


_OCR_UNUSABLE = frozenset({ExecStatus.ERROR, ExecStatus.INVALID_OUTPUT})


def decide_baseline1_status(facts: Baseline1Facts) -> Decision:
    """Baseline 1 decision. Rules are checked in order; the first match wins.

    1. OCR could not process the image or returned no usable text, or validation did not
       run -> ``failed``.
    2. Required document information is missing -> ``pending_evidence``.
    3. A value is malformed, the licence is expired, the DOB is in the future, a check is
       unknown, or OCR confidence is low -> ``needs_human_review``.
    4. Every check positively passed and OCR was confident -> ``verified_in_simulation``.

    KYC, policy retrieval and risk are outside Baseline 1 and are never treated as passed:
    ``verified_in_simulation`` here means "the document passed OCR and validation".
    """
    if facts.ocr_status is None or facts.ocr_status in _OCR_UNUSABLE:
        code = facts.ocr_error_code or ("NOT_RUN" if facts.ocr_status is None else "UNKNOWN")
        return Decision(final_status=FinalStatus.FAILED, reasons=[f"ocr_not_usable:{code}"],
                        automatic_approval_blocked=True)
    if not facts.validation_completed:
        return Decision(final_status=FinalStatus.FAILED,
                        reasons=["task_not_completed:validation"], automatic_approval_blocked=True)

    if facts.missing_fields:
        return Decision(
            final_status=FinalStatus.PENDING_EVIDENCE,
            reasons=["missing_fields:" + ",".join(facts.missing_fields)],
            automatic_approval_blocked=True,
        )

    reasons = [
        f"check:{name}:{value}"
        for name, value in facts.checks.model_dump().items()
        if value in _NOT_OK_CHECKS
    ]
    if facts.ocr_status == ExecStatus.LOW_CONFIDENCE:
        reasons.append("ocr:low_confidence")
    if reasons:
        return Decision(final_status=FinalStatus.NEEDS_HUMAN_REVIEW, reasons=reasons,
                        automatic_approval_blocked=True)

    positively_ok = (
        facts.ocr_status == ExecStatus.SUCCESS
        and all(v == CheckResult.PASS for v in facts.checks.model_dump().values())
        and not facts.missing_fields
    )
    if not positively_ok:  # unreachable with the enums above; kept so a future edit cannot pass
        return Decision(final_status=FinalStatus.NEEDS_HUMAN_REVIEW,
                        reasons=["decision:unrecognised_state"], automatic_approval_blocked=True)
    return Decision(final_status=FinalStatus.VERIFIED_IN_SIMULATION, reasons=[],
                    automatic_approval_blocked=False)

