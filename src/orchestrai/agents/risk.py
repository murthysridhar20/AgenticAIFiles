"""Risk agent wrapping the shared risk rules.

Reads ``checks``, ``verification`` and ``ocr_fields`` from the run context and ``jurisdiction``
and ``ocr_quality`` from the task inputs. Missing upstream results give ``unknown`` risk
(a business result), never ``low``.
"""

from orchestrai import rules
from orchestrai.agents.base import Context, check_task, failure, read_model, success
from orchestrai.clock import Clock, now
from orchestrai.schemas import (
    AgentResult,
    Capability,
    ErrorCode,
    ExecStatus,
    OcrFields,
    OcrQuality,
    Task,
    ValidationChecks,
    VerifyResult,
)


class RiskAgent:
    """Assigns the illustrative risk category."""

    agent_id = "risk_rules"
    capability = Capability.RISK

    def __init__(self, clock: Clock = now) -> None:
        self._clock = clock

    def run(self, task: Task, context: Context) -> AgentResult:
        """Categorise risk from the earlier results."""
        check_task(self, task)
        jurisdiction = task.inputs.get("jurisdiction")
        try:
            ocr_quality = OcrQuality(task.inputs.get("ocr_quality"))
        except ValueError:
            ocr_quality = None
        if not jurisdiction or ocr_quality is None:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL,
                           "missing input: jurisdiction or ocr_quality")
        try:
            verification = VerifyResult(context.get("verification", VerifyResult.UNKNOWN))
        except ValueError:
            verification = VerifyResult.UNKNOWN
        fields = read_model(context, "ocr_fields", OcrFields)
        output = rules.risk_category(
            checks=read_model(context, "checks", ValidationChecks),
            verification=verification,
            jurisdiction=jurisdiction,
            valid_till=fields.valid_till if fields else None,
            ocr_quality=ocr_quality,
            now=self._clock(),
        )
        return success(self, output)
