"""Retrieval agent wrapping a Retriever implementation.

An empty result is a business result (``evidence_status = insufficient``), not an error.
"""

from orchestrai import config
from orchestrai.agents.base import Context, check_task, failure, success
from orchestrai.retrieval.base import Retriever
from orchestrai.schemas import (
    AgentResult,
    Capability,
    ErrorCode,
    EvidenceStatus,
    ExecStatus,
    RetrievalOutput,
    Task,
)

# Default policy query per document type, used when the task gives no explicit ``query``.
DEFAULT_QUERIES: dict[str, str] = {
    "DRIVING_LICENCE": "driving licence required fields expiry",
}

# Second strategy per document type, tried when the default query finds nothing. A pipeline
# passes it as ``task.inputs["query"]``; this agent never switches queries on its own, because
# deciding to try again is an orchestration choice (the same split as D-16 for OCR).
ALTERNATE_QUERIES: dict[str, str] = {
    "DRIVING_LICENCE": "licence number name date of birth valid till address",
}


class RetrievalAgent:
    """Fetches supporting policy passages for the case."""

    capability = Capability.RETRIEVAL

    def __init__(self, retriever: Retriever, agent_id: str = "retrieval_keyword") -> None:
        self.agent_id = agent_id
        self._retriever = retriever

    def run(self, task: Task, context: Context) -> AgentResult:
        """Query the retriever; ``task.inputs`` may override ``query`` and ``k``."""
        check_task(self, task)
        document_type = task.inputs.get("document_type", "")
        query = task.inputs.get("query") or DEFAULT_QUERIES.get(document_type)
        if not query:
            return failure(self, ExecStatus.ERROR, ErrorCode.INTERNAL,
                           "missing input: query or a known document_type")
        k = int(task.inputs.get("k", config.RETRIEVAL_TOP_K))
        evidence = self._retriever.retrieve(query, k)
        status = EvidenceStatus.FOUND if evidence else EvidenceStatus.INSUFFICIENT
        return success(self, RetrievalOutput(evidence=evidence, evidence_status=status))
