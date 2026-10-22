"""Simulated KYC connectors: mock_connector_a and mock_connector_b.

Nothing here contacts a real registry. The "registry answer" for the applicant is the case's
``registry_record``, passed in through the task inputs. Results are labelled ``(simulated)``.

Comparison rule (D-27), against the *extracted* document fields:

- no record                                       -> not_found
- name (case-insensitive) or dob present on both sides and different -> mismatch
- a compared field missing from the document, or record status not ACTIVE -> inconclusive
- otherwise                                       -> match

A mismatch is a business result: the connector worked, so ``status = success``.
"""

from orchestrai.agents.base import Context, check_task, failure, read_model, success
from orchestrai.schemas import (
    AgentResult,
    Capability,
    ErrorCode,
    ExecStatus,
    KycOutput,
    OcrFields,
    RegistryRecord,
    RegistryStatus,
    Task,
    VerifyResult,
)


def _norm(value: str) -> str:
    return " ".join(value.split()).casefold()


def compare(fields: OcrFields, record: RegistryRecord | None) -> tuple[VerifyResult, list[str]]:
    """Return the verification result and the names of fields that differ."""
    if record is None:
        return VerifyResult.NOT_FOUND, []
    pairs = {"name": (fields.name, record.name), "dob": (fields.dob, record.dob)}
    differing = [
        name for name, (doc, reg) in pairs.items()
        if doc is not None and doc.strip() and _norm(doc) != _norm(reg)
    ]
    if differing:
        return VerifyResult.MISMATCH, differing
    doc_missing = any(doc is None or not doc.strip() for doc, _ in pairs.values())
    if doc_missing or record.status != RegistryStatus.ACTIVE:
        return VerifyResult.INCONCLUSIVE, []
    return VerifyResult.MATCH, []


class MockConnector:
    """A simulated identity-registry connector."""

    capability = Capability.KYC

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id

    def run(self, task: Task, context: Context) -> AgentResult:
        """Compare the extracted fields with the simulated registry record."""
        check_task(self, task)
        fields = read_model(context, "ocr_fields", OcrFields)
        if fields is None:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL, "missing input: ocr_fields")
        if "registry_record" not in task.inputs:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL,
                           "missing input: registry_record")
        record = read_model(task.inputs, "registry_record", RegistryRecord)
        result, differing = compare(fields, record)
        return success(self, KycOutput(
            verification=result,
            verification_source=f"{self.agent_id} (simulated)",
            verification_mismatches=differing,
        ))


def mock_connector_a() -> MockConnector:
    """The primary simulated connector."""
    return MockConnector("mock_connector_a")


def mock_connector_b() -> MockConnector:
    """The approved substitute connector (Tier 2)."""
    return MockConnector("mock_connector_b")
