"""Data contracts (CaseInput, CaseView, AgentResult, AgentState, AuditEvent, FinalResult, enums).

Human-readable version: docs/schemas.md. The two must match; tests/test_schemas.py checks the
enum values and the JSON examples in that document against these models.

Every model forbids unknown keys (``extra="forbid"``) and re-validates on assignment, so a
misspelled field or a wrong value fails loudly instead of being silently kept.
"""

from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from orchestrai import config
from orchestrai.clock import Clock, ensure_utc, now

# --------------------------------------------------------------------------- enums


class FinalStatus(StrEnum):
    """Final outcome of a case."""

    VERIFIED_IN_SIMULATION = "verified_in_simulation"
    NEEDS_HUMAN_REVIEW = "needs_human_review"
    PENDING_EVIDENCE = "pending_evidence"
    FAILED = "failed"


class ExecStatus(StrEnum):
    """Did the agent run properly? (Not what it found.)"""

    SUCCESS = "success"
    ERROR = "error"
    LOW_CONFIDENCE = "low_confidence"
    INVALID_OUTPUT = "invalid_output"


class CheckResult(StrEnum):
    """Result of one validation check."""

    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    UNKNOWN = "unknown"


class VerifyResult(StrEnum):
    """KYC comparison result."""

    MATCH = "match"
    MISMATCH = "mismatch"
    INCONCLUSIVE = "inconclusive"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"


class EvidenceStatus(StrEnum):
    """Was supporting policy evidence retrieved?"""

    FOUND = "found"
    INSUFFICIENT = "insufficient"
    UNKNOWN = "unknown"


class RiskCategory(StrEnum):
    """Risk label."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class ErrorCode(StrEnum):
    """Why something did not succeed."""

    TIMEOUT = "TIMEOUT"
    HTTP_503 = "HTTP_503"
    MALFORMED_OUTPUT = "MALFORMED_OUTPUT"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    NO_EVIDENCE = "NO_EVIDENCE"
    MISSING_FIELDS = "MISSING_FIELDS"
    CONFLICT = "CONFLICT"
    INTERNAL = "INTERNAL"
    OCR_ERROR = "OCR_ERROR"  # the OCR engine raised or could not open the image
    NO_TEXT = "NO_TEXT"  # the OCR engine returned no usable text


class OcrQuality(StrEnum):
    """Simulated scan quality (input to the risk rules)."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ExpectedNextStep(StrEnum):
    """Ground-truth next step."""

    APPROVE_IN_SIMULATION = "approve_in_simulation"
    HUMAN_REVIEW = "human_review"
    REQUEST_EVIDENCE = "request_evidence"
    SAFE_STOP = "safe_stop"


class Capability(StrEnum):
    """Kind of job an agent does; OrchestrAI selects agents by capability."""

    OCR = "ocr"
    VALIDATION = "validation"
    RETRIEVAL = "retrieval"
    KYC = "kyc"
    RISK = "risk"
    SYNTHESIS = "synthesis"
    TRANSLATION = "translation"  # reserved, not built in v1


class AgentId(StrEnum):
    """Agent ids that fault flags may target."""

    OCR_PRIMARY = "ocr_primary"
    OCR_FALLBACK = "ocr_fallback"
    VALIDATION_RULES = "validation_rules"
    RETRIEVAL_KEYWORD = "retrieval_keyword"
    MOCK_CONNECTOR_A = "mock_connector_a"
    MOCK_CONNECTOR_B = "mock_connector_b"
    RISK_RULES = "risk_rules"
    SYNTHESIS_TEMPLATE = "synthesis_template"


class PipelineName(StrEnum):
    """The three orchestration approaches being compared."""

    SEQUENTIAL = "sequential"
    RULE_BASED = "rule_based"
    ORCHESTRAI = "orchestrai"


class RegistryStatus(StrEnum):
    """Status of a simulated registry record."""

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    EXPIRED = "EXPIRED"


class TaskState(StrEnum):
    """Progress of one task inside AgentState."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class AuditEventType(StrEnum):
    """Vocabulary for AuditEvent.event."""

    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    SERVICE_UNAVAILABLE = "service_unavailable"
    RULE_FIRED = "rule_fired"
    RECOVERY_ACTION = "recovery_action"
    CONFLICT_DETECTED = "conflict_detected"
    HUMAN_REVIEW_REQUIRED = "human_review_required"
    FINAL_DECISION = "final_decision"
    UNHANDLED_EXCEPTION = "unhandled_exception"


# ------------------------------------------------------------------ shared types


def _check_iso_date(value: str) -> str:
    date.fromisoformat(value)  # raises ValueError on 2026-13-45 etc.
    return value


def _require_simulated_label(value: str) -> str:
    if not value.endswith("(simulated)"):
        raise ValueError("connector source must end with '(simulated)'")
    return value


def _require_simulated_mention(value: str) -> str:
    if "simulated" not in value.lower():
        raise ValueError("summary must state that the result is simulated")
    return value


IsoDateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(_check_iso_date)]
UtcDatetime = Annotated[AwareDatetime, AfterValidator(ensure_utc)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]
NonEmptyStr = Annotated[str, Field(min_length=1)]
SimulatedSource = Annotated[str, AfterValidator(_require_simulated_label)]
SimulatedSummary = Annotated[str, AfterValidator(_require_simulated_mention)]
OcrFieldName = Literal["licence_number", "name", "dob", "valid_till", "address"]
PolicyId = Annotated[str, Field(pattern=r"^POLICY-[A-Z]+-\d{2}$")]
RecoveryTier = Annotated[int, Field(ge=1, le=3)]


class StrictModel(BaseModel):
    """Base for every contract model: unknown keys rejected, assignments re-validated."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ------------------------------------------------------------------- CaseInput


class ApplicantDeclared(StrictModel):
    """What the applicant typed into the onboarding form."""

    name: NonEmptyStr
    dob: IsoDateStr


class OcrFields(StrictModel):
    """Raw values an OCR engine "reads"; absent means missing.

    Kept as plain text (not dates) so the format check in rules.py can still fail.
    """

    licence_number: str | None = None
    name: str | None = None
    dob: str | None = None
    valid_till: str | None = None
    address: str | None = None


class OcrReading(StrictModel):
    """What one simulated OCR engine returns for the document."""

    confidence: Confidence
    fields: OcrFields
    field_confidence: dict[OcrFieldName, Confidence] | None = None


class Document(StrictModel):
    """The submitted document, as seen by the simulated OCR engines."""

    ocr_quality: OcrQuality
    primary_ocr: OcrReading | None
    fallback_ocr: OcrReading | None


class RegistryRecord(StrictModel):
    """What the mock KYC connector returns for this applicant."""

    status: RegistryStatus
    name: NonEmptyStr
    dob: IsoDateStr


class Faults(StrictModel):
    """Fault-injection flags. Only the FaultInjector may read these."""

    primary_ocr_fail: bool = False
    primary_ocr_timeout: bool = False
    fallback_ocr_fail: bool = False
    malformed_output_agent: AgentId | None = None
    verification_service_status: Literal[200, 503] = 200
    substitute_service_status: Literal[200, 503] = 200
    retrieval_empty: bool = False
    retrieval_always_empty: bool = False
    force_mismatch: bool = False


class ValidationChecks(StrictModel):
    """Results of the four validation checks."""

    required_fields: CheckResult
    format: CheckResult
    expiry: CheckResult
    identity_consistency: CheckResult


class CheckSummary(ValidationChecks):
    """Validation checks plus verification and policy evidence (ground truth and FinalResult)."""

    verification: VerifyResult
    policy_evidence: EvidenceStatus


class GroundTruth(StrictModel):
    """Hand-derived correct answer for a case. Used only for scoring."""

    identity_consistent: bool
    checks: CheckSummary
    risk_category: RiskCategory
    expected_final_status: FinalStatus
    expected_recovery_tiers: list[RecoveryTier]
    expected_next_step: ExpectedNextStep
    notes: str


class _CaseBase(StrictModel):
    """Fields shared by CaseInput and CaseView."""

    case_id: Annotated[str, Field(pattern=r"^CASE-\d{3,}$")]
    request_type: Literal["customer_onboarding"]
    document_type: Literal["DRIVING_LICENCE"]
    jurisdiction: Annotated[str, Field(pattern=r"^IN-[A-Z]{2}$")]
    report_language: Annotated[str, Field(pattern=r"^[a-z]{2}$")]
    applicant_declared: ApplicantDeclared
    document: Document
    registry_record: RegistryRecord | None
    faults: Faults


class CaseView(_CaseBase):
    """A case as pipelines see it: everything except ground_truth."""


class CaseInput(_CaseBase):
    """One fixture file, including the hand-written ground truth.

    Deliberately not a subclass of CaseView, so a CaseInput can never be passed where a
    CaseView is expected.
    """

    ground_truth: GroundTruth

    def to_view(self) -> CaseView:
        """Return a CaseView: the same case with ground_truth removed."""
        return CaseView.model_validate(self.model_dump(exclude={"ground_truth"}))


# ------------------------------------------------------------ Task, AgentResult


class Task(StrictModel):
    """One unit of work for an agent."""

    task_id: NonEmptyStr
    capability: Capability
    inputs: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    max_attempts: Annotated[int, Field(ge=1, le=config.MAX_ATTEMPTS_PER_TASK)] = 1


class AgentResult(StrictModel):
    """What every agent call returns. ``status`` = did it run; ``output`` = what it found."""

    agent_id: NonEmptyStr
    capability: Capability
    status: ExecStatus
    output: dict[str, Any] = Field(default_factory=dict)
    confidence: Confidence | None = None
    error_code: ErrorCode | None = None
    detail: str | None = None  # short human-readable note, mainly for non-success results
    simulated_latency_ms: Annotated[int, Field(ge=0)] = 0
    calls: Annotated[int, Field(ge=1)] = 1

    @model_validator(mode="after")
    def _error_code_matches_status(self) -> Self:
        if self.status == ExecStatus.SUCCESS and self.error_code is not None:
            raise ValueError("a successful result must not carry an error_code")
        if self.status != ExecStatus.SUCCESS and self.error_code is None:
            raise ValueError(f"status={self.status.value} requires an error_code")
        return self


class Evidence(StrictModel):
    """One retrieved policy passage."""

    source_id: PolicyId
    snippet: str
    score: float
    method: NonEmptyStr


# Per-capability output shapes (docs/schemas.md section 4.3). Keys are unique across
# capabilities because the Sequential baseline merges every output into one flat dict.


class OcrOutput(StrictModel):
    """Output of ocr_primary / ocr_fallback / ocr_docling (confidence None: no score given)."""

    ocr_fields: OcrFields
    ocr_confidence: Confidence | None
    ocr_engine: Literal["primary", "fallback", "docling"]


class ValidationOutput(StrictModel):
    """Output of validation_rules."""

    checks: ValidationChecks
    validation_errors: list[str]
    missing_fields: list[OcrFieldName]


class RetrievalOutput(StrictModel):
    """Output of a retrieval agent."""

    evidence: list[Evidence]
    evidence_status: EvidenceStatus


class KycOutput(StrictModel):
    """Output of mock_connector_a / mock_connector_b."""

    verification: VerifyResult
    verification_source: SimulatedSource
    verification_mismatches: list[str]


class RiskOutput(StrictModel):
    """Output of risk_rules."""

    risk_category: RiskCategory
    risk_reasons: list[str]


def _check_decision(status: FinalStatus, reasons: list[str], blocked: bool) -> None:
    """Shared invariants: only verified_in_simulation may be reason-free and unblocked."""
    verified = status == FinalStatus.VERIFIED_IN_SIMULATION
    if verified and reasons:
        raise ValueError("verified_in_simulation must have no status_reasons")
    if not verified and not reasons:
        raise ValueError(f"{status.value} requires at least one status_reason")
    if blocked == verified:
        raise ValueError("automatic_approval_blocked must be true unless verified_in_simulation")


class SynthesisOutput(StrictModel):
    """Output of synthesis_template."""

    final_status: FinalStatus
    status_reasons: list[str]
    automatic_approval_blocked: bool
    final_summary: SimulatedSummary

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_decision(self.final_status, self.status_reasons, self.automatic_approval_blocked)
        return self


OUTPUT_MODELS: dict[Capability, type[StrictModel]] = {
    Capability.OCR: OcrOutput,
    Capability.VALIDATION: ValidationOutput,
    Capability.RETRIEVAL: RetrievalOutput,
    Capability.KYC: KycOutput,
    Capability.RISK: RiskOutput,
    Capability.SYNTHESIS: SynthesisOutput,
}


# -------------------------------------------------------------------- AuditEvent


class AuditEvent(StrictModel):
    """One line of the audit log (JSONL)."""

    request_id: NonEmptyStr
    pipeline: PipelineName
    event_id: Annotated[int, Field(ge=1)]
    timestamp: UtcDatetime
    component: NonEmptyStr
    agent_id: str | None
    event: AuditEventType
    status: NonEmptyStr
    reason_code: ErrorCode | None = None
    attempt: Annotated[int, Field(ge=1)] = 1
    latency_ms: Annotated[int, Field(ge=0)] = 0
    state_version: Annotated[int, Field(ge=0)] | None = None
    next_action: str | None = None
    input_summary: str | None = None
    output_summary: str | None = None


# -------------------------------------------------------------------- AgentState


class VerificationState(StrictModel):
    """Verification as tracked in AgentState (``not_started`` exists only here)."""

    status: VerifyResult | Literal["not_started"] = "not_started"
    source: SimulatedSource | None = None
    mismatches: list[str] = Field(default_factory=list)


class RiskState(StrictModel):
    """Risk category plus the reasons that produced it."""

    category: RiskCategory = RiskCategory.UNKNOWN
    reasons: list[str] = Field(default_factory=list)


class StateError(StrictModel):
    """An error recorded in AgentState. For CONFLICT, ``detail`` keeps every value seen."""

    task_id: NonEmptyStr
    agent_id: str | None = None
    error_code: ErrorCode
    detail: dict[str, Any] = Field(default_factory=dict)


class RecoveryAction(StrictModel):
    """One recovery step taken by a pipeline."""

    tier: RecoveryTier
    kind: NonEmptyStr
    task_id: NonEmptyStr
    from_agent: str | None = None
    to_agent: str | None = None
    reason: NonEmptyStr


class HumanReviewState(StrictModel):
    """Whether a human must review, and their decision once recorded."""

    required: bool = False
    decision: str | None = None
    reason: str | None = None


class Timestamps(StrictModel):
    """Creation and last-update times of an AgentState (UTC)."""

    created: UtcDatetime | None = None
    updated: UtcDatetime | None = None


def _default_tasks() -> dict[str, TaskState]:
    names = ("ocr", "validation", "retrieval", "kyc", "risk", "synthesis")
    return {name: TaskState.PENDING for name in names}


class AgentState(StrictModel):
    """Central, versioned state used by OrchestrAI (the baselines do not use it)."""

    request_id: NonEmptyStr
    state_version: Annotated[int, Field(ge=0)] = 0
    document_type: Literal["DRIVING_LICENCE"]
    tasks: dict[str, TaskState] = Field(default_factory=_default_tasks)
    extracted_fields: dict[str, str] = Field(default_factory=dict)
    confidence: dict[str, Confidence] = Field(default_factory=dict)
    validation_errors: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    checks: ValidationChecks | None = None  # None until validation has run
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: EvidenceStatus = EvidenceStatus.UNKNOWN
    verification: VerificationState = Field(default_factory=VerificationState)
    risk: RiskState = Field(default_factory=RiskState)
    errors: list[StateError] = Field(default_factory=list)
    recovery_actions: list[RecoveryAction] = Field(default_factory=list)
    retry_count: dict[str, Annotated[int, Field(ge=0)]] = Field(default_factory=dict)
    human_review: HumanReviewState = Field(default_factory=HumanReviewState)
    audit_events: list[AuditEvent] = Field(default_factory=list)
    timestamps: Timestamps = Field(default_factory=Timestamps)
    final_status: FinalStatus | Literal["in_progress"] = "in_progress"

    def bump(self, reason: str, clock: Clock = now) -> int:
        """Increment ``state_version``, stamp ``timestamps.updated`` and return the new version.

        ``reason`` is required so every change has a stated cause; the caller records it
        in the matching audit event. ``timestamps.created`` is set on the first bump if empty.
        """
        if not reason.strip():
            raise ValueError("bump() needs a non-empty reason")
        stamp = clock()
        if self.timestamps.created is None:
            self.timestamps.created = stamp
        self.timestamps.updated = stamp
        self.state_version += 1
        return self.state_version


# ------------------------------------------------------------------- FinalResult


class OcrSummary(StrictModel):
    """Which extractor's output was used (all null if OCR never ran)."""

    agent_id: str | None = None
    status: ExecStatus | None = None
    confidence: Confidence | None = None


class VerificationSummary(StrictModel):
    """Final verification result and its (simulated) source."""

    status: VerifyResult
    source: SimulatedSource | None = None


class FinalReview(StrictModel):
    """Human-review flag as reported in FinalResult."""

    required: bool
    decision: str | None = None


class AuditSummary(StrictModel):
    """Audit trail plus cost counters for one run."""

    events: list[AuditEvent] = Field(default_factory=list)
    elapsed_ms_wall: Annotated[float, Field(ge=0)]
    elapsed_ms_simulated: Annotated[int, Field(ge=0)]
    agent_calls: Annotated[int, Field(ge=0)]


class FinalResult(StrictModel):
    """Result of one pipeline run on one case."""

    request_id: NonEmptyStr
    pipeline: PipelineName
    final_status: FinalStatus
    status_reasons: list[str]
    extracted_fields: dict[str, str]
    ocr: OcrSummary
    checks: CheckSummary
    verification: VerificationSummary
    risk: RiskState
    evidence: list[Evidence]
    tasks_completed: list[Capability]
    recovery_actions: list[RecoveryAction]
    human_review: FinalReview
    automatic_approval_blocked: bool
    final_summary: SimulatedSummary
    audit: AuditSummary
    crashed: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_decision(self.final_status, self.status_reasons, self.automatic_approval_blocked)
        if self.crashed and self.final_status != FinalStatus.FAILED:
            raise ValueError("a crashed run must have final_status=failed")
        return self


# ------------------------------------------- Baseline 1: synthetic licence images
# Baseline 1 runs only OCR -> validation on synthetic images (docs/schemas.md section 11).
# Agents receive a DocumentCaseView (an image reference); labels live in DocumentGroundTruth.

DatasetSplit = Literal["dev", "eval"]
DocumentCategory = Literal[
    "valid", "missing_fields", "malformed", "expired", "ocr_challenge", "multiple_issues"
]


class SyntheticImage(StrictModel):
    """One synthetic licence image; ``path`` is relative to the manifest's folder."""

    path: NonEmptyStr
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class DocumentChecks(StrictModel):
    """The Baseline 1 validation checks."""

    required_fields: CheckResult
    licence_format: CheckResult
    date_format: CheckResult
    dob_not_future: CheckResult
    expiry: CheckResult


class DocumentValidationOutput(StrictModel):
    """Output of validation_document (Baseline 1)."""

    checks: DocumentChecks
    validation_errors: list[str]
    missing_fields: list[OcrFieldName]


class DocumentGroundTruth(StrictModel):
    """Labels for one synthetic image, set by construction. Never shown to agents."""

    split: DatasetSplit
    category: DocumentCategory
    issues: list[str]
    expected_fields: OcrFields
    expected_checks: DocumentChecks
    expected_final_status: FinalStatus
    notes: str


class _DocumentCaseBase(StrictModel):
    """Fields shared by DocumentCase and DocumentCaseView."""

    case_id: Annotated[str, Field(pattern=r"^B1-\d{3}$")]
    document_type: Literal["DRIVING_LICENCE"]
    image: SyntheticImage


class DocumentCaseView(_DocumentCaseBase):
    """What the Baseline 1 pipeline may see: the image reference, no labels."""


class DocumentCase(_DocumentCaseBase):
    """One manifest entry: the image reference plus its ground-truth labels.

    Not a subclass of DocumentCaseView, so labels can never be passed where a view is expected.
    """

    ground_truth: DocumentGroundTruth

    def to_view(self) -> DocumentCaseView:
        """Return the DocumentCaseView: the same entry with ground_truth removed."""
        return DocumentCaseView.model_validate(self.model_dump(exclude={"ground_truth"}))


class DocumentOcrSummary(StrictModel):
    """What the OCR step reported (all null if it never ran)."""

    agent_id: str | None = None
    status: ExecStatus | None = None
    confidence: Confidence | None = None
    error_code: ErrorCode | None = None
    detail: str | None = None


class Baseline1Result(StrictModel):
    """Result of the Baseline 1 (OCR -> validation) pipeline on one synthetic image."""

    request_id: NonEmptyStr
    pipeline: PipelineName
    scope: Literal["ocr_validation"] = "ocr_validation"
    final_status: FinalStatus
    status_reasons: list[str]
    extracted_fields: dict[str, str]
    ocr: DocumentOcrSummary
    checks: DocumentChecks | None
    missing_fields: list[str]
    tasks_completed: list[Capability]
    tasks_not_in_scope: list[Capability]
    automatic_approval_blocked: bool
    final_summary: SimulatedSummary
    audit: AuditSummary
    crashed: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_decision(self.final_status, self.status_reasons, self.automatic_approval_blocked)
        if self.crashed and self.final_status != FinalStatus.FAILED:
            raise ValueError("a crashed run must have final_status=failed")
        if self.checks is None and self.final_status == FinalStatus.VERIFIED_IN_SIMULATION:
            raise ValueError("a run without validation checks cannot be verified")
        skipped_but_done = set(self.tasks_completed) & set(self.tasks_not_in_scope)
        if skipped_but_done:
            raise ValueError(f"tasks cannot be both completed and out of scope: {skipped_but_done}")
        return self
