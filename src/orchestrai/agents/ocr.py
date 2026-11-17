"""OCR agents: simulated ocr_primary / ocr_fallback, and real Docling OCR (ocr_docling).

The simulated engines do no real OCR: each "reads" the fields that the fixture stores for it
(``document.primary_ocr`` / ``document.fallback_ocr``). ``ocr_docling`` (Baseline 1)
reads a synthetic image with Docling and parses the fields from the recognised text.

A reading below the confidence threshold is reported as ``low_confidence`` *with* its fields
and confidence: whether to stop, retry or fall back is the caller's decision, not the agent's
(D-16).
"""

import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from orchestrai import config
from orchestrai.agents.base import Context, check_task, failure, read_model
from orchestrai.schemas import (
    AgentResult,
    Capability,
    Document,
    ErrorCode,
    ExecStatus,
    OcrFields,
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


# ------------------------------------------------- Baseline 1: real OCR with Docling
# Adapted from the second intern's ``docling_ocr_extractor`` and ``_parse_fields``:
# - failures become explicit AgentResult statuses instead of ``(None, None)``;
# - the parser captures whatever follows a label (so a malformed date still reaches
#   validation and fails there), not only values that already look right;
# - labels are found anywhere in the text, because Docling sometimes merges several
#   "label - value" pairs onto one line, and a value may sit on the line after its label;
# - labels tolerate the O/0 confusion OCR makes (``D0B``); values are never corrected;
# - field names follow this project's schema (licence_number, name, dob, valid_till, address).

FIELD_LABELS: dict[str, str] = {
    "licence_number": r"(?:licen[cs]e|dl|id|document)\s*(?:number|n[o0]\.?|num|#)",
    "name": r"(?:full\s+)?name",
    "dob": r"(?:d[o0]b|d\.[o0]\.b\.?|date\s+[o0]f\s+birth)",
    "valid_till": r"(?:valid\s+(?:till|until|upt[o0]|up\s+t[o0]|t[o0])|expiry(?:\s+date)?"
                  r"|expires|date\s+[o0]f\s+expiry)",
    "address": r"(?:address|addr\.?)",
}
# A label must not sit inside a word (or right after a hyphen); it may be followed directly by
# its separator, because OCR sometimes drops the space ("DOB- 2003-03-24", dev image B1-053).
_LABELS = re.compile(
    "|".join(rf"(?P<{field}>(?<![\w-]){label}(?!\w))" for field, label in FIELD_LABELS.items()),
    re.IGNORECASE,
)
_BANNER = re.compile(r"synthetic\s*/\s*test\s+only.*$", re.IGNORECASE | re.MULTILINE)


def _clean(value: str) -> str:
    return " ".join(value.split()).strip(" :-–—|")


def parse_fields(text: str) -> OcrFields:
    """Pull the five licence fields out of OCR text. Unrecognised fields stay None.

    Every label occurrence is located in the text; a field's value is the first non-empty
    line of the text between its label and the next label (or the end). This handles
    "Label: value" lines, a value on the line after its label, and several pairs merged
    onto one line. The first occurrence of a field wins. Values are kept as read.
    """
    text = _BANNER.sub("", text)
    matches = list(_LABELS.finditer(text))
    found: dict[str, str] = {}
    for i, match in enumerate(matches):
        field = match.lastgroup
        if field is None or field in found:
            continue
        stop = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        segment = text[match.end():stop]
        value = next((_clean(line) for line in segment.splitlines() if _clean(line)), "")
        if value:
            found[field] = value
    return OcrFields(**found)


Converter = Callable[[Path], tuple[str, float | None]]
_docling_converter: object | None = None


def docling_convert(path: Path) -> tuple[str, float | None]:
    """Run Docling on one image and return (text, mean confidence or None).

    Docling is imported lazily (it is an optional dependency: ``pip install -e ".[ocr]"``)
    and the converter is created once, because loading its models is slow.
    """
    global _docling_converter
    if _docling_converter is None:
        from docling.document_converter import DocumentConverter

        _docling_converter = DocumentConverter()
    result = _docling_converter.convert(str(path))  # type: ignore[attr-defined]
    status = str(getattr(result, "status", "")).lower()
    if "failure" in status:
        raise RuntimeError(f"docling conversion status {status}")
    text = result.document.export_to_text()
    score = getattr(getattr(result, "confidence", None), "mean_score", None)
    try:
        confidence = float(score) if score is not None else None
    except (TypeError, ValueError):
        confidence = None
    if confidence is not None and not (math.isfinite(confidence) and 0.0 <= confidence <= 1.0):
        confidence = None
    return text, confidence


class DoclingOcrAgent:
    """Reads a synthetic licence image with Docling and parses the five fields."""

    agent_id = "ocr_docling"
    capability = Capability.OCR

    def __init__(self, converter: Converter | None = None,
                 threshold: float = config.DOCLING_CONFIDENCE_THRESHOLD) -> None:
        self._convert = converter or docling_convert
        self._threshold = threshold

    def run(self, task: Task, context: Context) -> AgentResult:
        """OCR ``task.inputs['image_path']``; every failure is a status, never a raise."""
        check_task(self, task)
        raw_path = task.inputs.get("image_path")
        if not raw_path:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL, "missing input: image_path")
        path = Path(raw_path)
        if not path.is_file():
            return failure(self, ExecStatus.ERROR, ErrorCode.OCR_ERROR,
                           f"image file not found: {path.name}")
        try:
            text, confidence = self._convert(path)
        except Exception as exc:  # the OCR engine failing on an image is an expected failure
            return failure(self, ExecStatus.ERROR, ErrorCode.OCR_ERROR,
                           f"OCR engine raised {type(exc).__name__}: {str(exc)[:80]}")
        if not text or not text.strip():
            return failure(self, ExecStatus.ERROR, ErrorCode.NO_TEXT, "OCR returned no text")
        fields = parse_fields(text)
        if not any(fields.model_dump().values()):
            return failure(self, ExecStatus.ERROR, ErrorCode.NO_TEXT,
                           "no licence field labels recognised in the OCR text")

        output = OcrOutput(ocr_fields=fields, ocr_confidence=confidence,
                           ocr_engine="docling").model_dump(mode="json")
        if confidence is None or confidence < self._threshold:
            reason = ("OCR engine gave no confidence score" if confidence is None
                      else f"confidence {confidence:.3f} below {self._threshold}")
            return AgentResult(agent_id=self.agent_id, capability=self.capability,
                               status=ExecStatus.LOW_CONFIDENCE, output=output,
                               confidence=confidence, error_code=ErrorCode.LOW_CONFIDENCE,
                               detail=reason)
        return AgentResult(agent_id=self.agent_id, capability=self.capability,
                           status=ExecStatus.SUCCESS, output=output, confidence=confidence)
