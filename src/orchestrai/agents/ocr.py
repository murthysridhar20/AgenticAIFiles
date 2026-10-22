"""Simulated OCR agents: ocr_primary and ocr_fallback.

There is no real OCR. Each engine "reads" the fields that the fixture stores for it
(``document.primary_ocr`` / ``document.fallback_ocr``). A reading below the confidence
threshold is reported as ``low_confidence`` *with* its fields and confidence: whether to stop,
retry or fall back is the caller's decision, not the agent's (D-16).
"""

from typing import Literal

from orchestrai import config
from orchestrai.agents.base import Context, check_task, failure, read_model
from orchestrai.schemas import (
    AgentResult,
    Capability,
    Document,
    ErrorCode,
    ExecStatus,
    OcrOutput,
    Task,
)

Engine = Literal["primary", "fallback"]


class OcrAgent:
    """Returns one simulated engine's reading of the document."""

    capability = Capability.OCR

    def __init__(self, agent_id: str, engine: Engine) -> None:
        self.agent_id = agent_id
        self.engine: Engine = engine

    def run(self, task: Task, context: Context) -> AgentResult:
        """Read the document; low confidence is a non-success status, not an exception."""
        check_task(self, task)
        document = read_model(task.inputs, "document", Document)
        if document is None:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL, "missing input: document")
        reading = document.primary_ocr if self.engine == "primary" else document.fallback_ocr
        if reading is None:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL,
                           f"no {self.engine} engine output")

        output = OcrOutput(ocr_fields=reading.fields, ocr_confidence=reading.confidence,
                           ocr_engine=self.engine).model_dump(mode="json")
        if reading.confidence < config.OCR_CONFIDENCE_THRESHOLD:
            return AgentResult(
                agent_id=self.agent_id,
                capability=self.capability,
                status=ExecStatus.LOW_CONFIDENCE,
                output=output,
                confidence=reading.confidence,
                error_code=ErrorCode.LOW_CONFIDENCE,
                detail=f"confidence {reading.confidence} below {config.OCR_CONFIDENCE_THRESHOLD}",
            )
        return AgentResult(agent_id=self.agent_id, capability=self.capability,
                           status=ExecStatus.SUCCESS, output=output, confidence=reading.confidence)


def ocr_primary() -> OcrAgent:
    """The primary OCR agent."""
    return OcrAgent("ocr_primary", "primary")


def ocr_fallback() -> OcrAgent:
    """The fallback OCR agent (Tier 1 alternate)."""
    return OcrAgent("ocr_fallback", "fallback")
