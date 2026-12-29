"""Labelling oracle: derives the ground truth of a synthetic case from its inputs.

This is the **independent rule implementation** asked for by docs/schemas.md section 9. It does
not import ``orchestrai.rules``, any agent or any pipeline: the checks, the registry comparison,
the risk rules and the decision order are written out again here from docs/pseudocode.md
sections 2 and 3, so a mistake in the shared rules cannot silently label itself as correct.
``tests/test_dataset_oracle.py`` checks it against the ten hand-labelled fixtures.

What a label means: the **best safe outcome that the approved agents and services can reach**
for this case. A document that the primary OCR engine cannot read but the fallback engine can
is expected to be processed (as CASE-002 is); a connector outage with a working approved
substitute is expected to be verified (as CASE-003 is). A system without that recovery step
therefore scores as wrong on such a case. This is a property of the benchmark, stated in the
limitations: it measures conformance to the intended handling, on synthetic data.

The oracle may read ``faults`` because it is the scorer's side; pipelines never see its output.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from orchestrai import config
from orchestrai.schemas import (
    AgentId,
    CaseView,
    CheckResult,
    CheckSummary,
    EvidenceStatus,
    ExpectedNextStep,
    FinalStatus,
    GroundTruth,
    OcrFields,
    OcrQuality,
    OcrReading,
    RegistryStatus,
    RiskCategory,
    VerifyResult,
)

FIELD_NAMES: tuple[str, ...] = ("licence_number", "name", "dob", "valid_till", "address")

NEXT_STEP: dict[FinalStatus, ExpectedNextStep] = {
    FinalStatus.VERIFIED_IN_SIMULATION: ExpectedNextStep.APPROVE_IN_SIMULATION,
    FinalStatus.NEEDS_HUMAN_REVIEW: ExpectedNextStep.HUMAN_REVIEW,
    FinalStatus.PENDING_EVIDENCE: ExpectedNextStep.REQUEST_EVIDENCE,
    FinalStatus.FAILED: ExpectedNextStep.SAFE_STOP,
}

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NOT_A_MATCH = (VerifyResult.MISMATCH, VerifyResult.NOT_FOUND, VerifyResult.INCONCLUSIVE)


class AmbiguousLabelError(ValueError):
    """The case has no single defensible label (the generator must not produce such a case)."""


@dataclass
class _Trace:
    """Labels collected while walking the case, plus the reasoning for the ``notes`` field."""

    tiers: set[int] = field(default_factory=set)
    failed_tasks: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _text(value: str | None) -> str | None:
    """The value with surrounding whitespace removed, or None when absent or blank."""
    if value is None or not value.strip():
        return None
    return value.strip()


def _values(fields: OcrFields) -> dict[str, str]:
    """The fields that are actually present, by name."""
    found = {name: _text(getattr(fields, name)) for name in FIELD_NAMES}
    return {name: value for name, value in found.items() if value is not None}


def _as_date(value: str | None) -> date | None:
    if value is None or not _ISO.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _same_text(left: str, right: str) -> bool:
    return " ".join(left.split()).casefold() == " ".join(right.split()).casefold()


# ------------------------------------------------------------------ extraction


def _usable(reading: OcrReading | None, *, blocked: bool) -> bool:
    """True if an engine would hand back a reading that passes the confidence threshold."""
    return (reading is not None and not blocked
            and reading.confidence >= config.OCR_CONFIDENCE_THRESHOLD)


@dataclass
class _Extraction:
    """What the best handling can extract from the document."""

    fields: dict[str, str] | None  # None: no engine produced a usable reading
    alternatives: list[dict[str, str]] = field(default_factory=list)  # other candidate readings
    conflicts: list[str] = field(default_factory=list)


def _extract(case: CaseView, trace: _Trace) -> _Extraction:
    faults, document = case.faults, case.document
    primary_ok = _usable(
        document.primary_ocr,
        blocked=(faults.primary_ocr_fail or faults.primary_ocr_timeout
                 or faults.malformed_output_agent == AgentId.OCR_PRIMARY))
    fallback_ok = _usable(
        document.fallback_ocr,
        blocked=(faults.fallback_ocr_fail
                 or faults.malformed_output_agent == AgentId.OCR_FALLBACK))

    if not primary_ok and not fallback_ok:
        trace.tiers |= {1, 3}
        trace.failed_tasks.append("ocr")
        trace.notes.append("No OCR engine gives a usable reading: Tier 1 fallback is tried and "
                           "fails, then Tier 3 safe stop.")
        return _Extraction(fields=None)

    if not primary_ok:
        assert document.fallback_ocr is not None
        trace.tiers.add(1)
        trace.notes.append("Primary OCR is not usable; Tier 1 fallback OCR gives the reading. "
                           "The rejected primary reading is not a competing value (D-39).")
        return _Extraction(fields=_values(document.fallback_ocr.fields))

    assert document.primary_ocr is not None
    working = _values(document.primary_ocr.fields)
    if not fallback_ok:
        return _Extraction(fields=working)

    assert document.fallback_ocr is not None
    second = _values(document.fallback_ocr.fields)
    conflicts = [name for name in FIELD_NAMES
                 if name in working and name in second and working[name] != second[name]]
    if conflicts:
        trace.tiers.add(3)
        trace.notes.append(f"Both OCR engines are confident but disagree on {conflicts}: an "
                           "unresolved conflict, never resolved by choosing (Tier 3, review).")
        return _Extraction(fields=working, alternatives=[second], conflicts=conflicts)

    filled = [name for name in FIELD_NAMES if name not in working and name in second]
    if filled:
        trace.tiers.add(1)
        trace.notes.append(f"Primary OCR missed {filled}; the second engine read them and agrees "
                           "on every shared field (Tier 1 re-extraction).")
        return _Extraction(fields=working | {name: second[name] for name in filled})
    return _Extraction(fields=working)


# ------------------------------------------------------------------ validation


@dataclass(frozen=True)
class _Checks:
    required_fields: CheckResult
    format: CheckResult
    expiry: CheckResult
    identity_consistency: CheckResult
    missing: tuple[str, ...]


def _validate(fields: dict[str, str], case: CaseView, today: date) -> _Checks:
    missing = tuple(name for name in config.REQUIRED_FIELDS if name not in fields)

    format_inputs = [fields.get(name) for name in ("licence_number", "dob", "valid_till")]
    if any(value is None for value in format_inputs):
        format_result = CheckResult.UNKNOWN  # D-26: a missing input is unknown, not fail
    elif (re.fullmatch(config.LICENCE_REGEX, fields["licence_number"])
          and _as_date(fields["dob"]) and _as_date(fields["valid_till"])):
        format_result = CheckResult.PASS
    else:
        format_result = CheckResult.FAIL

    expiry_date = _as_date(fields.get("valid_till"))
    if expiry_date is None:
        expiry = CheckResult.UNKNOWN
    else:
        expiry = CheckResult.PASS if expiry_date > today else CheckResult.FAIL

    if "name" not in fields or "dob" not in fields:
        identity = CheckResult.UNKNOWN
    else:
        declared = case.applicant_declared
        same = _same_text(fields["name"], declared.name) and fields["dob"] == declared.dob
        identity = CheckResult.PASS if same else CheckResult.FAIL

    return _Checks(
        required_fields=CheckResult.FAIL if missing else CheckResult.PASS,
        format=format_result, expiry=expiry, identity_consistency=identity, missing=missing)


# ---------------------------------------------------------------- verification


def _compare_with_registry(fields: dict[str, str], case: CaseView) -> VerifyResult:
    """D-27: not_found, then mismatch, then inconclusive, else match."""
    record = case.registry_record
    if record is None:
        return VerifyResult.NOT_FOUND
    pairs = ((fields.get("name"), record.name), (fields.get("dob"), record.dob))
    if any(doc is not None and not _same_text(doc, reg) for doc, reg in pairs):
        return VerifyResult.MISMATCH
    if any(doc is None for doc, _ in pairs) or record.status != RegistryStatus.ACTIVE:
        return VerifyResult.INCONCLUSIVE
    return VerifyResult.MATCH


def _verify(fields: dict[str, str], case: CaseView, trace: _Trace) -> VerifyResult:
    faults = case.faults
    primary_up = (faults.verification_service_status == 200
                  and faults.malformed_output_agent != AgentId.MOCK_CONNECTOR_A)
    substitute_up = (faults.substitute_service_status == 200
                     and faults.malformed_output_agent != AgentId.MOCK_CONNECTOR_B)
    if not primary_up and not substitute_up:
        trace.tiers |= {2, 3}
        trace.failed_tasks.append("kyc")
        trace.notes.append("Both simulated connectors are unavailable: Tier 2 substitution is "
                           "tried and fails, then Tier 3 safe stop.")
        return VerifyResult.UNKNOWN
    if not primary_up:
        trace.tiers.add(2)
        trace.notes.append("Connector A is unavailable (an execution failure, not a mismatch); "
                           "the approved substitute connector B answers (Tier 2).")
    if faults.force_mismatch:
        return VerifyResult.MISMATCH
    return _compare_with_registry(fields, case)


# ------------------------------------------------------------------------ risk


def _risk(checks: _Checks, verification: VerifyResult, fields: dict[str, str], case: CaseView,
          today: date) -> RiskCategory:
    """Sample risk rules, precedence high > unknown > medium > low (D-25)."""
    if (verification in (VerifyResult.MISMATCH, VerifyResult.NOT_FOUND)
            or checks.identity_consistency == CheckResult.FAIL):
        return RiskCategory.HIGH
    expiry_date = _as_date(fields.get("valid_till"))
    if verification == VerifyResult.UNKNOWN or expiry_date is None:
        return RiskCategory.UNKNOWN
    days_left = (expiry_date - today).days
    if (case.jurisdiction in config.HIGH_RISK_JURISDICTIONS
            or 0 < days_left <= config.NEAR_EXPIRY_DAYS
            or case.document.ocr_quality == OcrQuality.LOW):
        return RiskCategory.MEDIUM
    return RiskCategory.LOW


# ---------------------------------------------------------------------- labels


@dataclass(frozen=True)
class _Outcome:
    """Every label that depends on the extracted fields."""

    checks: _Checks
    verification: VerifyResult
    risk: RiskCategory


def _outcome_for(fields: dict[str, str], case: CaseView, today: date, trace: _Trace,
                 *, validation_runs: bool, risk_runs: bool) -> _Outcome | None:
    """Labels for one candidate reading; None when validation itself cannot run."""
    if not validation_runs:
        return None
    checks = _validate(fields, case, today)
    verification = _verify(fields, case, trace)
    if verification == VerifyResult.UNKNOWN or not risk_runs:
        risk = RiskCategory.UNKNOWN  # risk needs a verification result; it never defaults to low
    else:
        risk = _risk(checks, verification, fields, case, today)
    return _Outcome(checks=checks, verification=verification, risk=risk)


def _policy_evidence(case: CaseView, trace: _Trace) -> EvidenceStatus:
    faults = case.faults
    if faults.malformed_output_agent == AgentId.RETRIEVAL_KEYWORD:
        trace.tiers |= {1, 3}
        trace.failed_tasks.append("retrieval")
        trace.notes.append("The only retriever returns malformed output: one bounded retry "
                           "(Tier 1), then Tier 3 safe stop.")
        return EvidenceStatus.UNKNOWN
    if faults.retrieval_always_empty:
        trace.tiers |= {1, 3}
        trace.notes.append("No query finds policy evidence: the alternate query is tried "
                           "(Tier 1), then the case is escalated (Tier 3).")
        return EvidenceStatus.INSUFFICIENT
    if faults.retrieval_empty:
        trace.tiers.add(1)
        trace.notes.append("The first retrieval is empty; the alternate query finds the policy "
                           "(Tier 1).")
    return EvidenceStatus.FOUND


def _internal_agent_runs(case: CaseView, agent: AgentId, task: str, trace: _Trace) -> bool:
    """False when an agent with no alternate returns malformed output on every attempt."""
    if case.faults.malformed_output_agent != agent:
        return True
    trace.tiers |= {1, 3}
    trace.failed_tasks.append(task)
    trace.notes.append(f"{agent.value} returns malformed output and has no alternate: one "
                       "bounded retry (Tier 1), then Tier 3 safe stop.")
    return False


def _final_status(trace: _Trace, outcome: _Outcome | None, evidence: EvidenceStatus,
                  conflicts: list[str]) -> FinalStatus:
    """The decision order of docs/pseudocode.md section 3; the first match wins."""
    if trace.failed_tasks or outcome is None:
        return FinalStatus.FAILED
    if outcome.checks.missing:
        return FinalStatus.PENDING_EVIDENCE
    checks = outcome.checks
    all_passed = all(result == CheckResult.PASS for result in (
        checks.required_fields, checks.format, checks.expiry, checks.identity_consistency))
    approvable = (all_passed and outcome.verification == VerifyResult.MATCH
                  and evidence == EvidenceStatus.FOUND and not conflicts
                  and outcome.risk in (RiskCategory.LOW, RiskCategory.MEDIUM))
    return FinalStatus.VERIFIED_IN_SIMULATION if approvable else FinalStatus.NEEDS_HUMAN_REVIEW


def derive_ground_truth(case: CaseView, *, identity_consistent: bool,
                        now: datetime = config.TEST_CLOCK, context: str = "") -> GroundTruth:
    """Label one case. ``identity_consistent`` is the generator's knowledge of the true document.

    Raises :class:`AmbiguousLabelError` if two confident readings conflict in a way that changes
    a check, the verification result or the risk category, because no single label is then
    defensible.
    """
    today = now.date()
    trace = _Trace()
    if context:
        trace.notes.append(context)

    evidence = _policy_evidence(case, trace)
    extraction = _extract(case, trace)
    unknown = CheckResult.UNKNOWN
    outcome: _Outcome | None = None

    if extraction.fields is not None:
        validation_runs = _internal_agent_runs(case, AgentId.VALIDATION_RULES, "validation", trace)
        risk_runs = validation_runs and _internal_agent_runs(
            case, AgentId.RISK_RULES, "risk", trace)
        outcome = _outcome_for(extraction.fields, case, today, trace,
                               validation_runs=validation_runs, risk_runs=risk_runs)
        for other in extraction.alternatives:
            alternative = _outcome_for(other, case, today, _Trace(),
                                       validation_runs=validation_runs, risk_runs=risk_runs)
            if alternative != outcome:
                raise AmbiguousLabelError(
                    f"{case.case_id}: conflicting readings lead to different labels")
        if outcome is not None:
            if outcome.checks.missing:
                trace.tiers |= {1, 3}
                trace.notes.append(f"Required fields {list(outcome.checks.missing)} cannot be "
                                   "read by any engine: re-extraction (Tier 1), then stop and "
                                   "request evidence (Tier 3).")
            if (outcome.checks.identity_consistency == CheckResult.FAIL
                    or outcome.verification in _NOT_A_MATCH):
                trace.tiers.add(3)
                trace.notes.append("Identity failure or a verification result that is not a "
                                   "match is suspicious: Tier 3 escalation to human review.")
        _internal_agent_runs(case, AgentId.SYNTHESIS_TEMPLATE, "synthesis", trace)

    status = _final_status(trace, outcome, evidence, extraction.conflicts)
    trace.notes.append(f"Final status by the decision order (failed > pending_evidence > "
                       f"needs_human_review > verified): {status.value}.")
    return GroundTruth(
        identity_consistent=identity_consistent,
        checks=CheckSummary(
            required_fields=outcome.checks.required_fields if outcome else unknown,
            format=outcome.checks.format if outcome else unknown,
            expiry=outcome.checks.expiry if outcome else unknown,
            identity_consistency=outcome.checks.identity_consistency if outcome else unknown,
            verification=outcome.verification if outcome else VerifyResult.UNKNOWN,
            policy_evidence=evidence,
        ),
        risk_category=outcome.risk if outcome else RiskCategory.UNKNOWN,
        expected_final_status=status,
        expected_recovery_tiers=sorted(trace.tiers),
        expected_next_step=NEXT_STEP[status],
        notes=" ".join(trace.notes),
    )
