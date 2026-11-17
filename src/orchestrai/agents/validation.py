"""Validation agents wrapping the shared validation rules.

``validation_rules`` (framework) reads ``ocr_fields`` from the run context and
``applicant_declared`` from the task inputs. ``validation_document`` (Baseline 1) checks the
document fields alone. Failed checks are a business result (``status = success``); only absent
inputs are an error.
"""

from orchestrai import rules
from orchestrai.agents.base import Context, check_task, failure, read_model, success
from orchestrai.clock import Clock, now
from orchestrai.schemas import (
    AgentResult,
    ApplicantDeclared,
    Capability,
    ErrorCode,
    ExecStatus,
    OcrFields,
    Task,
)


class ValidationAgent:
    """Runs required-fields, format, expiry and identity checks."""

    agent_id = "validation_rules"
    capability = Capability.VALIDATION

    def __init__(self, clock: Clock = now) -> None:
        self._clock = clock

    def run(self, task: Task, context: Context) -> AgentResult:
        """Validate the extracted fields against the declared identity."""
        check_task(self, task)
        fields = read_model(context, "ocr_fields", OcrFields)
        declared = read_model(task.inputs, "applicant_declared", ApplicantDeclared)
        inputs = {"ocr_fields": fields, "applicant_declared": declared}
        missing = [name for name, value in inputs.items() if value is None]
        if missing:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL,
                           "missing input: " + ",".join(missing))
        assert fields is not None and declared is not None
        return success(self, rules.validate(fields, declared, self._clock()))


class DocumentValidationAgent:
    """Baseline 1 validation: the five document checks in ``rules.validate_document``.

    Reads only ``ocr_fields`` from the run context; there is no applicant form in Baseline 1.
    """

    agent_id = "validation_document"
    capability = Capability.VALIDATION

    def __init__(self, clock: Clock = now) -> None:
        self._clock = clock

    def run(self, task: Task, context: Context) -> AgentResult:
        """Validate the fields the OCR step extracted."""
        check_task(self, task)
        fields = read_model(context, "ocr_fields", OcrFields)
        if fields is None:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL, "missing input: ocr_fields")
        return success(self, rules.validate_document(fields, self._clock()))
