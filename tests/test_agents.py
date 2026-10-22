"""Tests for the agents, the registry and the agent/case boundary."""

import re
from pathlib import Path

import pytest

from helpers import load_case, run_agent, view
from orchestrai.agents import build_default_registry
from orchestrai.agents.base import Agent, AgentRegistry, build_task
from orchestrai.agents.kyc import MockConnector, mock_connector_a, mock_connector_b
from orchestrai.agents.ocr import ocr_fallback, ocr_primary
from orchestrai.agents.retrieval import RetrievalAgent
from orchestrai.agents.risk import RiskAgent
from orchestrai.agents.synthesis import SynthesisAgent
from orchestrai.agents.validation import ValidationAgent
from orchestrai.retrieval.keyword import KeywordRetriever
from orchestrai.rules import REQUIRED_TASKS
from orchestrai.schemas import (
    OUTPUT_MODELS,
    AgentResult,
    Capability,
    ErrorCode,
    ExecStatus,
    Task,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "orchestrai"


def ocr_context(case_id: str, engine: str = "primary") -> dict:
    """Context holding a fixture's OCR fields, as a pipeline would after the OCR step."""
    reading = getattr(load_case(case_id).document, f"{engine}_ocr")
    return {"ocr_fields": reading.fields.model_dump(mode="json")}


def assert_valid_output(result: AgentResult) -> None:
    """A successful result's output matches its capability's output model."""
    assert result.status == ExecStatus.SUCCESS
    OUTPUT_MODELS[result.capability].model_validate(result.output)


# ------------------------------------------------------------------- OCR


def test_ocr_primary_success() -> None:
    result = run_agent(ocr_primary(), view("CASE-001"))
    assert_valid_output(result)
    assert result.confidence == 0.98
    assert result.output["ocr_engine"] == "primary"
    assert result.output["ocr_fields"]["licence_number"] == "DL-SAMPLE-MH-000123"
    assert result.simulated_latency_ms == 0  # latency is assigned by the FaultInjector


def test_ocr_primary_low_confidence_keeps_fields() -> None:
    result = run_agent(ocr_primary(), view("CASE-002"))
    assert result.status == ExecStatus.LOW_CONFIDENCE
    assert result.error_code == ErrorCode.LOW_CONFIDENCE
    assert result.confidence == 0.31
    assert result.output["ocr_fields"]["name"] == "Ravi Sampie"  # the caller decides what to do


def test_ocr_fallback_success() -> None:
    result = run_agent(ocr_fallback(), view("CASE-002"))
    assert_valid_output(result)
    assert result.confidence == 0.91
    assert result.output["ocr_engine"] == "fallback"


def test_ocr_fallback_without_engine_output_is_an_error() -> None:
    result = run_agent(ocr_fallback(), view("CASE-001"))
    assert result.status == ExecStatus.ERROR
    assert result.error_code == ErrorCode.INTERNAL
    assert result.detail == "no fallback engine output"
    assert result.output == {}


def test_ocr_missing_input_is_an_error() -> None:
    task = Task(task_id="ocr", capability="ocr")
    result = ocr_primary().run(task, {})
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


def test_agent_refuses_task_for_another_capability() -> None:
    with pytest.raises(ValueError, match="got a kyc task"):
        ocr_primary().run(Task(task_id="x", capability="kyc"), {})


# ------------------------------------------------------------- validation


def test_validation_success() -> None:
    result = run_agent(ValidationAgent(), view("CASE-001"), ocr_context("CASE-001"))
    assert_valid_output(result)
    assert set(result.output["checks"].values()) == {"pass"}


def test_validation_reports_missing_fields_as_business_result() -> None:
    result = run_agent(ValidationAgent(), view("CASE-007"), ocr_context("CASE-007"))
    assert_valid_output(result)
    assert result.output["missing_fields"] == ["valid_till", "address"]
    assert result.output["checks"]["required_fields"] == "fail"


def test_validation_without_ocr_fields_is_an_error() -> None:
    result = run_agent(ValidationAgent(), view("CASE-001"), {})
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)
    assert "ocr_fields" in (result.detail or "")


# --------------------------------------------------------------- retrieval


class EmptyRetriever:
    method = "none"

    def retrieve(self, query: str, k: int) -> list:
        return []


def test_retrieval_finds_licence_policy() -> None:
    result = run_agent(RetrievalAgent(KeywordRetriever()), view("CASE-001"))
    assert_valid_output(result)
    assert result.output["evidence_status"] == "found"
    assert result.output["evidence"][0]["source_id"] == "POLICY-DL-01"


def test_retrieval_empty_is_insufficient_not_an_error() -> None:
    result = run_agent(RetrievalAgent(EmptyRetriever()), view("CASE-001"))
    assert_valid_output(result)
    assert result.output == {"evidence": [], "evidence_status": "insufficient"}


def test_retrieval_query_can_be_overridden() -> None:
    task = Task(task_id="r", capability="retrieval",
                inputs={"query": "human review mandatory conflicting values", "k": 1})
    result = RetrievalAgent(KeywordRetriever()).run(task, {})
    assert [e["source_id"] for e in result.output["evidence"]] == ["POLICY-REVIEW-04"]


def test_retrieval_without_query_or_document_type_is_an_error() -> None:
    result = RetrievalAgent(KeywordRetriever()).run(Task(task_id="r", capability="retrieval"), {})
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


# --------------------------------------------------------------------- KYC


@pytest.mark.parametrize(
    ("case_id", "expected"),
    [("CASE-001", "match"), ("CASE-004", "inconclusive"), ("CASE-009", "match")],
)
def test_kyc_compares_document_with_registry(case_id: str, expected: str) -> None:
    result = run_agent(mock_connector_a(), view(case_id), ocr_context(case_id))
    assert_valid_output(result)
    assert result.output["verification"] == expected


def test_kyc_mismatch_is_a_successful_run() -> None:
    context = {"ocr_fields": ocr_context("CASE-001")["ocr_fields"] | {"name": "Someone Else"}}
    result = run_agent(mock_connector_a(), view("CASE-001"), context)
    assert result.status == ExecStatus.SUCCESS
    assert result.error_code is None
    assert result.output["verification"] == "mismatch"
    assert result.output["verification_mismatches"] == ["name"]


def test_kyc_no_record_is_not_found() -> None:
    case_view = view("CASE-001").model_copy(update={"registry_record": None})
    result = run_agent(mock_connector_a(), case_view, ocr_context("CASE-001"))
    assert result.output["verification"] == "not_found"


def test_kyc_missing_document_dob_is_inconclusive() -> None:
    context = {"ocr_fields": ocr_context("CASE-001")["ocr_fields"] | {"dob": None}}
    result = run_agent(mock_connector_a(), view("CASE-001"), context)
    assert result.output["verification"] == "inconclusive"


@pytest.mark.parametrize("factory", [mock_connector_a, mock_connector_b])
def test_kyc_source_is_labelled_simulated(factory) -> None:
    connector = factory()
    result = run_agent(connector, view("CASE-001"), ocr_context("CASE-001"))
    assert result.output["verification_source"] == f"{connector.agent_id} (simulated)"


def test_kyc_without_inputs_is_an_error() -> None:
    no_fields = run_agent(mock_connector_a(), view("CASE-001"), {})
    no_record = mock_connector_a().run(Task(task_id="k", capability="kyc"), ocr_context("CASE-001"))
    for result in (no_fields, no_record):
        assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


# -------------------------------------------------------------------- risk


def test_risk_low_for_clean_case() -> None:
    context = ocr_context("CASE-001") | {
        "checks": {"required_fields": "pass", "format": "pass", "expiry": "pass",
                   "identity_consistency": "pass"},
        "verification": "match",
    }
    result = run_agent(RiskAgent(), view("CASE-001"), context)
    assert_valid_output(result)
    assert result.output == {"risk_category": "low", "risk_reasons": []}


def test_risk_unknown_when_upstream_results_missing() -> None:
    result = run_agent(RiskAgent(), view("CASE-001"), {})
    assert_valid_output(result)
    assert result.output["risk_category"] == "unknown"


def test_risk_without_case_inputs_is_an_error() -> None:
    result = RiskAgent().run(Task(task_id="r", capability="risk"), {})
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


# --------------------------------------------------------------- synthesis

HAPPY_CONTEXT = {
    "completed_tasks": [str(t) for t in REQUIRED_TASKS],
    "missing_fields": [],
    "checks": {"required_fields": "pass", "format": "pass", "expiry": "pass",
               "identity_consistency": "pass"},
    "verification": "match",
    "evidence_status": "found",
    "risk_category": "low",
}


def test_synthesis_verified_summary_says_simulated() -> None:
    result = run_agent(SynthesisAgent(), view("CASE-001"), HAPPY_CONTEXT)
    assert_valid_output(result)
    assert result.output["final_status"] == "verified_in_simulation"
    assert result.output["final_summary"].startswith("Simulated verification only")


def test_synthesis_review_blocks_approval() -> None:
    result = run_agent(SynthesisAgent(), view("CASE-001"), HAPPY_CONTEXT | {"conflicts": ["dob"]})
    assert result.output["final_status"] == "needs_human_review"
    assert result.output["automatic_approval_blocked"] is True
    assert "Automatic approval blocked." in result.output["final_summary"]


def test_synthesis_with_empty_context_fails_safely() -> None:
    result = run_agent(SynthesisAgent(), view("CASE-001"), {})
    assert_valid_output(result)
    assert result.output["final_status"] == "failed"


def test_synthesis_with_garbage_facts_is_invalid_output() -> None:
    result = run_agent(SynthesisAgent(), view("CASE-001"), HAPPY_CONTEXT | {"verification": "ok"})
    assert result.status == ExecStatus.INVALID_OUTPUT
    assert result.error_code == ErrorCode.MALFORMED_OUTPUT


# ---------------------------------------------------------------- registry


def test_default_registry_matches_capability_table() -> None:
    registry = build_default_registry()
    table = {
        Capability.OCR: ["ocr_primary", "ocr_fallback"],
        Capability.VALIDATION: ["validation_rules"],
        Capability.RETRIEVAL: ["retrieval_keyword"],
        Capability.KYC: ["mock_connector_a", "mock_connector_b"],
        Capability.RISK: ["risk_rules"],
        Capability.SYNTHESIS: ["synthesis_template"],
    }
    for capability, ids in table.items():
        assert [a.agent_id for a in registry.agents_for(capability)] == ids
        assert registry.primary(capability).agent_id == ids[0]
        assert [a.agent_id for a in registry.alternates(capability)] == ids[1:]
    assert set(registry.capabilities()) == set(table)


def test_every_registered_agent_follows_the_protocol() -> None:
    registry = build_default_registry()
    for capability in registry.capabilities():
        for agent in registry.agents_for(capability):
            assert isinstance(agent, Agent)
            assert agent.capability == capability


def test_registry_rejects_duplicate_ids_and_unknown_capability() -> None:
    registry = AgentRegistry()
    registry.register(MockConnector("mock_connector_a"), primary=True)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(MockConnector("mock_connector_a"))
    with pytest.raises(KeyError):
        registry.primary(Capability.OCR)


# ------------------------------------------------------ the agent/case boundary


def test_build_task_refuses_a_case_input_with_ground_truth() -> None:
    with pytest.raises(TypeError, match="CaseView"):
        build_task("ocr", Capability.OCR, load_case("CASE-001"))  # type: ignore[arg-type]


def test_task_inputs_never_carry_faults_or_ground_truth() -> None:
    case_view = view("CASE-010")
    for capability in Capability:
        inputs = build_task(capability, capability, case_view).inputs
        assert "faults" not in inputs
        assert "ground_truth" not in inputs


AGENT_SOURCES = sorted((SRC / "agents").glob("*.py")) + sorted((SRC / "retrieval").glob("*.py"))


@pytest.mark.parametrize("path", AGENT_SOURCES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_agent_code_never_reads_faults_or_ground_truth(path: Path) -> None:
    code = path.read_text(encoding="utf-8")
    assert not re.search(r"\.(faults|ground_truth)\b", code)
    assert not re.search(r"""["'](faults|ground_truth)["']""", code)
    assert "orchestrai.faults" not in code and "import faults" not in code
