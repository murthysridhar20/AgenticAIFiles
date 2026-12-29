"""FaultInjector wrapper that simulates agent and service failures from case fault flags.

Faults live here, outside the agents, so every pipeline runs identical agent code (D-06).
Only this module reads ``faults``. The injector also assigns every call's simulated latency
from a seeded RNG: nothing sleeps, and the same (case, agent, attempt, run) always gets the
same number.

For measurement, :func:`observe_calls` records every result an injector hands back, independently
of what the pipeline chooses to log. The benchmark uses it to detect silent failures.
"""

import hashlib
import random
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from orchestrai import config
from orchestrai.agents.base import Agent, Context
from orchestrai.schemas import (
    AgentResult,
    Capability,
    CaseView,
    ErrorCode,
    EvidenceStatus,
    ExecStatus,
    Faults,
    RetrievalOutput,
    Task,
    VerifyResult,
)

_observed: ContextVar[list[AgentResult] | None] = ContextVar("observed_calls", default=None)


@contextmanager
def observe_calls() -> Iterator[list[AgentResult]]:
    """Collect every AgentResult returned by any FaultInjector inside the ``with`` block."""
    calls: list[AgentResult] = []
    token = _observed.set(calls)
    try:
        yield calls
    finally:
        _observed.reset(token)


def _record(result: AgentResult) -> AgentResult:
    calls = _observed.get()
    if calls is not None:
        calls.append(result.model_copy())
    return result


def simulated_latency_ms(
    case_id: str, agent_id: str, capability: Capability, attempt: int, run_idx: int,
    *, seed: int = config.SEED,
) -> int:
    """Deterministic simulated latency for one call (D-29: SHA-256, not Python's ``hash()``)."""
    key = f"{seed}|{case_id}|{agent_id}|{attempt}|{run_idx}".encode()
    rng = random.Random(int.from_bytes(hashlib.sha256(key).digest()[:8], "big"))
    low, high = config.SIM_LATENCY_MS_RANGE[capability]
    return rng.randint(low, high)


class FaultInjector:
    """Wraps one agent for one case run and applies that case's fault flags."""

    def __init__(self, agent: Agent, faults: Faults, *, case_id: str, run_idx: int = 0) -> None:
        self.agent = agent
        self.faults = faults
        self.case_id = case_id
        self.run_idx = run_idx

    @property
    def agent_id(self) -> str:
        """The wrapped agent's id."""
        return self.agent.agent_id

    @property
    def capability(self) -> Capability:
        """The wrapped agent's capability."""
        return Capability(self.agent.capability)

    def run(self, task: Task, context: Context, attempt: int = 1) -> AgentResult:
        """Run the agent with faults applied. ``attempt`` starts at 1 for each task."""
        latency = simulated_latency_ms(self.case_id, self.agent_id, self.capability,
                                       attempt, self.run_idx)
        injected = self._injected_failure(attempt, latency)
        if injected is not None:
            return _record(injected)

        result = self.agent.run(task, context)
        if not isinstance(result, AgentResult):
            raise TypeError(f"{self.agent_id} returned {type(result).__name__}, not AgentResult")
        return _record(self._after_run(result, latency))

    # -- faults that replace the agent call ---------------------------------------------

    def _injected_failure(self, attempt: int, latency: int) -> AgentResult | None:
        f, aid = self.faults, self.agent_id
        if f.malformed_output_agent is not None and f.malformed_output_agent == aid:
            return self._result(ExecStatus.INVALID_OUTPUT, ErrorCode.MALFORMED_OUTPUT,
                                "injected: malformed output", latency)
        if aid == "ocr_primary" and f.primary_ocr_timeout:
            return self._result(ExecStatus.ERROR, ErrorCode.TIMEOUT,
                                "injected: primary OCR timeout", config.TIMEOUT_MS)
        if aid == "ocr_fallback" and f.fallback_ocr_fail:
            return self._result(ExecStatus.ERROR, ErrorCode.INTERNAL,
                                "injected: fallback OCR failure", latency)
        if aid == "mock_connector_a" and f.verification_service_status == 503:
            return self._result(ExecStatus.ERROR, ErrorCode.HTTP_503,
                                "injected: verification service unavailable", latency)
        if aid == "mock_connector_b" and f.substitute_service_status == 503:
            return self._result(ExecStatus.ERROR, ErrorCode.HTTP_503,
                                "injected: substitute service unavailable", latency)
        if self.capability == Capability.RETRIEVAL and (
                f.retrieval_always_empty or (f.retrieval_empty and attempt == 1)):
            empty = RetrievalOutput(evidence=[], evidence_status=EvidenceStatus.INSUFFICIENT)
            return AgentResult(agent_id=aid, capability=self.capability, status=ExecStatus.SUCCESS,
                               output=empty.model_dump(mode="json"),
                               detail="injected: retrieval returns nothing",
                               simulated_latency_ms=latency)
        return None

    # -- faults that change a real result -----------------------------------------------

    def _after_run(self, result: AgentResult, latency: int) -> AgentResult:
        update: dict = {"simulated_latency_ms": latency}
        f, aid = self.faults, self.agent_id
        if aid == "ocr_primary" and f.primary_ocr_fail and result.status in (
            ExecStatus.SUCCESS, ExecStatus.LOW_CONFIDENCE
        ):
            # keep the raw fields and confidence; the caller decides what to do (D-16)
            update |= {"status": ExecStatus.LOW_CONFIDENCE, "error_code": ErrorCode.LOW_CONFIDENCE,
                       "detail": "injected: primary OCR failure"}
        if (self.capability == Capability.KYC and f.force_mismatch
                and result.status == ExecStatus.SUCCESS):
            # a business result: the connector still worked, so status stays success
            update |= {"output": result.output | {"verification": VerifyResult.MISMATCH.value},
                       "detail": "injected: forced mismatch"}
        return AgentResult.model_validate(result.model_dump() | update)

    def _result(
        self, status: ExecStatus, code: ErrorCode, detail: str, latency: int
    ) -> AgentResult:
        return AgentResult(agent_id=self.agent_id, capability=self.capability, status=status,
                           error_code=code, detail=detail, simulated_latency_ms=latency)


def inject(agent: Agent, case_view: CaseView, run_idx: int = 0) -> FaultInjector:
    """Wrap ``agent`` with the fault flags of ``case_view``."""
    return FaultInjector(agent, case_view.faults, case_id=case_view.case_id, run_idx=run_idx)
