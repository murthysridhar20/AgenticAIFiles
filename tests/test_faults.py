"""Tests for the FaultInjector and simulated latency (one test per fault flag)."""

import os
import subprocess
import sys

import pytest

from helpers import load_case, view
from orchestrai import config
from orchestrai.agents.base import build_task
from orchestrai.agents.kyc import mock_connector_a, mock_connector_b
from orchestrai.agents.ocr import ocr_fallback, ocr_primary
from orchestrai.agents.retrieval import RetrievalAgent
from orchestrai.agents.validation import ValidationAgent
from orchestrai.faults import inject, simulated_latency_ms
from orchestrai.retrieval.keyword import KeywordRetriever
from orchestrai.schemas import Capability, CaseView, ErrorCode, ExecStatus


def run(agent, case_view: CaseView, context: dict | None = None, attempt: int = 1):
    """Run ``agent`` through the FaultInjector for ``case_view``."""
    task = build_task(agent.capability, agent.capability, case_view)
    return inject(agent, case_view).run(task, context or {}, attempt=attempt)


def ocr_fields(case_id: str) -> dict:
    reading = load_case(case_id).document.primary_ocr
    assert reading is not None
    return {"ocr_fields": reading.fields.model_dump(mode="json")}


# ------------------------------------------------------------- no fault


def test_no_fault_passes_result_through_with_latency() -> None:
    case_view = view("CASE-001")
    plain = ocr_primary().run(build_task("ocr", Capability.OCR, case_view), {})
    wrapped = run(ocr_primary(), case_view)
    assert wrapped.model_dump(exclude={"simulated_latency_ms"}) == plain.model_dump(
        exclude={"simulated_latency_ms"})
    low, high = config.SIM_LATENCY_MS_RANGE["ocr"]
    assert low <= wrapped.simulated_latency_ms <= high


# ---------------------------------------------------------- each flag


def test_primary_ocr_fail_reports_low_confidence_but_keeps_fields() -> None:
    result = run(ocr_primary(), view("CASE-001", primary_ocr_fail=True))
    assert result.status == ExecStatus.LOW_CONFIDENCE
    assert result.error_code == ErrorCode.LOW_CONFIDENCE
    assert result.output["ocr_fields"]["name"] == "Asha Example"
    assert result.confidence == 0.98


def test_primary_ocr_timeout_reports_timeout_latency() -> None:
    result = run(ocr_primary(), view("CASE-001", primary_ocr_timeout=True))
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.TIMEOUT)
    assert result.simulated_latency_ms == config.TIMEOUT_MS
    assert result.output == {}


def test_fallback_ocr_fail_is_an_error() -> None:
    result = run(ocr_fallback(), view("CASE-002", fallback_ocr_fail=True))
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


def test_primary_faults_do_not_touch_the_fallback_agent() -> None:
    result = run(ocr_fallback(), view("CASE-002", primary_ocr_fail=True, primary_ocr_timeout=True))
    assert result.status == ExecStatus.SUCCESS


def test_verification_503_hits_connector_a_only() -> None:
    case_view = view("CASE-003")  # verification_service_status = 503 in the fixture
    a = run(mock_connector_a(), case_view, ocr_fields("CASE-003"))
    b = run(mock_connector_b(), case_view, ocr_fields("CASE-003"))
    assert (a.status, a.error_code) == (ExecStatus.ERROR, ErrorCode.HTTP_503)
    assert "verification" not in a.output  # an outage is never reported as a mismatch
    assert b.status == ExecStatus.SUCCESS
    assert b.output["verification"] == "match"


def test_substitute_503_hits_connector_b_only() -> None:
    case_view = view("CASE-001", substitute_service_status=503)
    a = run(mock_connector_a(), case_view, ocr_fields("CASE-001"))
    b = run(mock_connector_b(), case_view, ocr_fields("CASE-001"))
    assert a.status == ExecStatus.SUCCESS
    assert (b.status, b.error_code) == (ExecStatus.ERROR, ErrorCode.HTTP_503)


def test_retrieval_empty_only_affects_the_first_attempt() -> None:
    case_view = view("CASE-005")  # retrieval_empty = true in the fixture
    agent = RetrievalAgent(KeywordRetriever())
    first = run(agent, case_view, attempt=1)
    second = run(agent, case_view, attempt=2)
    assert first.status == ExecStatus.SUCCESS
    assert first.output == {"evidence": [], "evidence_status": "insufficient"}
    assert second.output["evidence_status"] == "found"


def test_force_mismatch_is_a_business_result() -> None:
    result = run(mock_connector_a(), view("CASE-001", force_mismatch=True), ocr_fields("CASE-001"))
    assert result.status == ExecStatus.SUCCESS
    assert result.error_code is None
    assert result.output["verification"] == "mismatch"


def test_malformed_output_hits_only_the_named_agent() -> None:
    case_view = view("CASE-001", malformed_output_agent="validation_rules")
    bad = run(ValidationAgent(), case_view, ocr_fields("CASE-001"))
    fine = run(ocr_primary(), case_view)
    assert (bad.status, bad.error_code) == (ExecStatus.INVALID_OUTPUT, ErrorCode.MALFORMED_OUTPUT)
    assert fine.status == ExecStatus.SUCCESS


def test_case_010_everything_fails() -> None:
    case_view = view("CASE-010")
    results = {
        "ocr_primary": run(ocr_primary(), case_view),
        "ocr_fallback": run(ocr_fallback(), case_view),
        "mock_connector_a": run(mock_connector_a(), case_view, ocr_fields("CASE-010")),
        "mock_connector_b": run(mock_connector_b(), case_view, ocr_fields("CASE-010")),
    }
    assert {k: r.error_code for k, r in results.items()} == {
        "ocr_primary": ErrorCode.LOW_CONFIDENCE,
        "ocr_fallback": ErrorCode.INTERNAL,
        "mock_connector_a": ErrorCode.HTTP_503,
        "mock_connector_b": ErrorCode.HTTP_503,
    }
    assert all(r.status != ExecStatus.SUCCESS for r in results.values())


# ------------------------------------------------------------- latency


def test_latency_is_deterministic_and_in_range() -> None:
    for capability, (low, high) in config.SIM_LATENCY_MS_RANGE.items():
        a = simulated_latency_ms("CASE-001", "x", Capability(capability), 1, 0)
        assert a == simulated_latency_ms("CASE-001", "x", Capability(capability), 1, 0)
        assert low <= a <= high


def test_latency_varies_with_attempt_and_run() -> None:
    values = {simulated_latency_ms("CASE-001", "ocr_primary", Capability.OCR, attempt, run_idx)
              for attempt in (1, 2) for run_idx in range(5)}
    assert len(values) > 1


def test_latency_does_not_depend_on_python_hash_seed() -> None:
    """D-29: Python randomises str hashing per process; our latency must not change."""
    code = ("from orchestrai.faults import simulated_latency_ms;"
            "from orchestrai.schemas import Capability;"
            "print(simulated_latency_ms('CASE-001','ocr_primary',Capability.OCR,1,0))")
    outputs = set()
    for seed in ("1", "2", "3"):
        env = os.environ | {"PYTHONHASHSEED": seed}
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                             text=True, check=True)
        outputs.add(out.stdout.strip())
    assert outputs == {str(simulated_latency_ms("CASE-001", "ocr_primary", Capability.OCR, 1, 0))}


def test_agent_returning_garbage_is_a_bug_not_a_fault() -> None:
    class Broken:
        agent_id = "broken"
        capability = Capability.OCR

        def run(self, task, context):
            return {"status": "success"}

    with pytest.raises(TypeError, match="not AgentResult"):
        run(Broken(), view("CASE-001"))
