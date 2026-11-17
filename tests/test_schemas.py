"""Tests for the data contracts in orchestrai.schemas.

The JSON examples and enum tables in docs/schemas.md are parsed and checked against the
models, so the document and the code cannot silently drift apart.
"""

import copy
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from orchestrai import config, schemas
from orchestrai.clock import fixed
from orchestrai.schemas import (
    AgentResult,
    AgentState,
    AuditEvent,
    CaseInput,
    CaseView,
    DocumentCase,
    FinalResult,
    Task,
)

DOC = Path(__file__).resolve().parents[1] / "docs" / "schemas.md"

# Which model each JSON example in docs/schemas.md belongs to, keyed by its heading.
EXAMPLE_MODELS: dict[str, type[BaseModel] | None] = {
    "### 2.6 Example: CASE-001 (happy path)": CaseInput,
    "### 2.7 Example: a fault case (service substitution, CASE-003 pattern)": None,  # partial
    "### 4.4 Example AgentResult (connector outage vs. business mismatch)": AgentResult,
    "## 5. AgentState": AgentState,
    "## 6. AuditEvent": AuditEvent,
    "## 7. FinalResult": FinalResult,
    "### 11.3 Example manifest line": DocumentCase,
}


def doc_examples() -> list[tuple[str, dict[str, Any]]]:
    """Return (heading, parsed JSON) for every ```json block in docs/schemas.md."""
    examples = []
    heading = ""
    in_block = False
    lines: list[str] = []
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if not in_block and line.startswith("#"):
            heading = line.strip()
        elif line.strip() == "```json":
            in_block, lines = True, []
        elif in_block and line.strip() == "```":
            in_block = False
            examples.append((heading, json.loads("\n".join(lines))))
        elif in_block:
            lines.append(line)
    return examples


def doc_example(model: type[BaseModel]) -> dict[str, Any]:
    """Return a deep copy of the first doc example for ``model``."""
    for heading, data in doc_examples():
        if EXAMPLE_MODELS.get(heading) is model:
            return copy.deepcopy(data)
    raise LookupError(f"no example for {model.__name__} in {DOC.name}")


def set_path(data: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """Set a dotted ``path`` inside ``data`` (in place) and return ``data``."""
    *parents, last = path.split(".")
    target = data
    for key in parents:
        target = target[key]
    target[last] = value
    return data


# ------------------------------------------------------------- doc <-> code sync


def test_every_doc_example_is_mapped_to_a_model() -> None:
    headings = [heading for heading, _ in doc_examples()]
    assert headings, "no JSON examples found in docs/schemas.md"
    unmapped = [h for h in headings if h not in EXAMPLE_MODELS]
    assert not unmapped, f"new JSON example(s) in docs/schemas.md need a model: {unmapped}"


MAPPED_EXAMPLES = [(h, d) for h, d in doc_examples() if EXAMPLE_MODELS.get(h) is not None]


@pytest.mark.parametrize(
    ("heading", "data"),
    MAPPED_EXAMPLES,
    ids=[f"{EXAMPLE_MODELS[h].__name__}-{i}" for i, (h, _) in enumerate(MAPPED_EXAMPLES)],
)
def test_doc_example_validates_and_round_trips_via_json(heading: str, data: dict) -> None:
    model = EXAMPLE_MODELS[heading]
    assert model is not None
    obj = model.model_validate(data)
    again = model.model_validate_json(obj.model_dump_json())
    assert again == obj


def test_enum_values_match_doc_table() -> None:
    text = DOC.read_text(encoding="utf-8")
    rows = re.findall(r"^\| `(\w+)` \| (.+?) \| .+? \| (?:stable|proposed) \|$", text, re.M)
    assert len(rows) >= 9
    for enum_name, values_cell in rows:
        doc_values = set(re.findall(r"`([^`]+)`", values_cell))
        code_values = {member.value for member in getattr(schemas, enum_name)}
        assert doc_values == code_values, enum_name


def test_default_agent_state_matches_doc_initial_value() -> None:
    state = AgentState(request_id="CASE-001", document_type="DRIVING_LICENCE")
    assert json.loads(state.model_dump_json()) == doc_example(AgentState)


# ------------------------------------------------------------------ CaseInput


def test_case_input_round_trips_via_json() -> None:
    case = CaseInput.model_validate(doc_example(CaseInput))
    assert CaseInput.model_validate_json(case.model_dump_json()) == case


@pytest.mark.parametrize(
    "path",
    [
        "surprise",
        "applicant_declared.surprise",
        "document.surprise",
        "document.primary_ocr.surprise",
        "document.primary_ocr.fields.photo",
        "registry_record.surprise",
        "faults.surprise",
        "ground_truth.surprise",
        "ground_truth.checks.surprise",
    ],
)
def test_unknown_fields_are_rejected(path: str) -> None:
    data = set_path(doc_example(CaseInput), path, "x")
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CaseInput.model_validate(data)


@pytest.mark.parametrize(
    ("path", "bad_value"),
    [
        ("ground_truth.expected_final_status", "verified"),  # must be verified_in_simulation
        ("ground_truth.expected_next_step", "approve"),
        ("ground_truth.risk_category", "elevated"),  # map to "high" before loading
        ("ground_truth.checks.format", "passed"),
        ("ground_truth.checks.verification", "ok"),
        ("ground_truth.checks.policy_evidence", "yes"),
        ("document.ocr_quality", "excellent"),
        ("registry_record.status", "active"),
        ("faults.malformed_output_agent", "unknown_agent"),
        ("faults.verification_service_status", 500),
        ("request_type", "loan_application"),
        ("document_type", "PASSPORT"),
    ],
)
def test_invalid_enum_values_are_rejected(path: str, bad_value: Any) -> None:
    data = set_path(doc_example(CaseInput), path, bad_value)
    with pytest.raises(ValidationError):
        CaseInput.model_validate(data)


@pytest.mark.parametrize(
    ("path", "bad_value"),
    [
        ("case_id", "case-1"),
        ("jurisdiction", "MH"),
        ("applicant_declared.dob", "12/06/1994"),
        ("applicant_declared.dob", "2026-13-45"),
        ("registry_record.dob", "1994-02-30"),
        ("document.primary_ocr.confidence", 1.5),
        ("document.primary_ocr.field_confidence", {"photo": 0.5}),
        ("ground_truth.expected_recovery_tiers", [4]),
    ],
)
def test_invalid_formats_are_rejected(path: str, bad_value: Any) -> None:
    data = set_path(doc_example(CaseInput), path, bad_value)
    with pytest.raises(ValidationError):
        CaseInput.model_validate(data)


def test_ocr_fields_stay_raw_text_so_format_check_can_fail_later() -> None:
    data = set_path(doc_example(CaseInput), "document.primary_ocr.fields.licence_number", "XX-1")
    case = CaseInput.model_validate(data)
    assert case.document.primary_ocr is not None
    assert case.document.primary_ocr.fields.licence_number == "XX-1"


def test_missing_ocr_field_is_none() -> None:
    data = doc_example(CaseInput)
    del data["document"]["primary_ocr"]["fields"]["address"]
    case = CaseInput.model_validate(data)
    assert case.document.primary_ocr is not None
    assert case.document.primary_ocr.fields.address is None


def test_nullable_document_parts_must_still_be_present() -> None:
    data = doc_example(CaseInput)
    del data["registry_record"]
    with pytest.raises(ValidationError, match="registry_record"):
        CaseInput.model_validate(data)


# ------------------------------------------------------------------- CaseView


def test_case_view_has_no_ground_truth() -> None:
    view = CaseInput.model_validate(doc_example(CaseInput)).to_view()
    assert isinstance(view, CaseView)
    assert not hasattr(view, "ground_truth")
    assert "ground_truth" not in view.model_dump()
    assert "ground_truth" not in view.model_dump_json()


def test_case_view_keeps_everything_else() -> None:
    case = CaseInput.model_validate(doc_example(CaseInput))
    assert case.to_view().model_dump() == case.model_dump(exclude={"ground_truth"})


def test_case_view_rejects_ground_truth() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CaseView.model_validate(doc_example(CaseInput))


def test_case_input_is_not_a_case_view() -> None:
    case = CaseInput.model_validate(doc_example(CaseInput))
    assert not isinstance(case, CaseView)


# ---------------------------------------------------------- Task, AgentResult


def test_task_attempts_are_bounded_by_config() -> None:
    Task(task_id="ocr", capability="ocr", max_attempts=config.MAX_ATTEMPTS_PER_TASK)
    with pytest.raises(ValidationError):
        Task(task_id="ocr", capability="ocr", max_attempts=config.MAX_ATTEMPTS_PER_TASK + 1)
    with pytest.raises(ValidationError):
        Task(task_id="ocr", capability="ocr", max_attempts=0)


def test_business_mismatch_is_a_successful_execution() -> None:
    result = AgentResult(
        agent_id="mock_connector_a",
        capability="kyc",
        status="success",
        output={"verification": "mismatch"},
        simulated_latency_ms=0,
    )
    assert result.status == "success"
    assert result.error_code is None


def test_non_success_requires_error_code() -> None:
    with pytest.raises(ValidationError, match="requires an error_code"):
        AgentResult(agent_id="mock_connector_a", capability="kyc", status="error",
                    simulated_latency_ms=0)


def test_success_must_not_carry_error_code() -> None:
    with pytest.raises(ValidationError, match="must not carry an error_code"):
        AgentResult(agent_id="mock_connector_a", capability="kyc", status="success",
                    error_code="HTTP_503", simulated_latency_ms=0)


def test_invalid_exec_status_is_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentResult(agent_id="ocr_primary", capability="ocr", status="ok", simulated_latency_ms=0)


def test_output_keys_are_unique_across_capabilities() -> None:
    seen: dict[str, str] = {}
    for capability, model in schemas.OUTPUT_MODELS.items():
        for key in model.model_fields:
            assert key not in seen, f"{key} used by both {seen.get(key)} and {capability}"
            seen[key] = capability


def test_kyc_source_must_be_labelled_simulated() -> None:
    with pytest.raises(ValidationError, match="simulated"):
        schemas.KycOutput(verification="match", verification_source="mock_connector_a",
                          verification_mismatches=[])


# ------------------------------------------------------------------ AgentState


def test_bump_increments_version_and_updates_timestamp() -> None:
    state = AgentState(request_id="CASE-001", document_type="DRIVING_LICENCE")
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=5)

    assert state.bump("planned", clock=fixed(t0)) == 1
    assert state.timestamps.created == t0
    assert state.timestamps.updated == t0

    assert state.bump("ocr done", clock=fixed(t1)) == 2
    assert state.state_version == 2
    assert state.timestamps.created == t0
    assert state.timestamps.updated == t1


def test_bump_defaults_to_test_clock() -> None:
    state = AgentState(request_id="CASE-001", document_type="DRIVING_LICENCE")
    state.bump("planned")
    assert state.timestamps.updated == config.TEST_CLOCK


def test_bump_requires_a_reason() -> None:
    state = AgentState(request_id="CASE-001", document_type="DRIVING_LICENCE")
    with pytest.raises(ValueError, match="reason"):
        state.bump("  ")
    assert state.state_version == 0


def test_agent_state_rejects_bad_assignment() -> None:
    state = AgentState(request_id="CASE-001", document_type="DRIVING_LICENCE")
    with pytest.raises(ValidationError):
        state.final_status = "verified"
    with pytest.raises(ValidationError):
        state.tasks = {"ocr": "finished"}


# ------------------------------------------------------------------ AuditEvent


def test_audit_timestamp_serialises_as_utc_z() -> None:
    event = AuditEvent.model_validate(doc_example(AuditEvent))
    assert json.loads(event.model_dump_json())["timestamp"] == "2026-01-01T00:00:00Z"


def test_audit_timestamp_is_normalised_to_utc() -> None:
    data = doc_example(AuditEvent)
    data["timestamp"] = datetime(2026, 1, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    event = AuditEvent.model_validate(data)
    assert event.timestamp == config.TEST_CLOCK
    assert event.timestamp.utcoffset() == timedelta(0)


def test_audit_timestamp_must_be_timezone_aware() -> None:
    data = doc_example(AuditEvent)
    data["timestamp"] = "2026-01-01T00:00:00"
    with pytest.raises(ValidationError):
        AuditEvent.model_validate(data)


def test_audit_event_name_must_be_in_vocabulary() -> None:
    data = doc_example(AuditEvent)
    data["event"] = "step_exploded"
    with pytest.raises(ValidationError):
        AuditEvent.model_validate(data)


# ----------------------------------------------------------------- FinalResult


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"status_reasons": ["x"]}, "must have no status_reasons"),
        ({"final_status": "needs_human_review", "automatic_approval_blocked": True},
         "requires at least one status_reason"),
        ({"automatic_approval_blocked": True}, "automatic_approval_blocked"),
        ({"final_status": "failed", "status_reasons": ["extract:TIMEOUT"]},
         "automatic_approval_blocked"),
        ({"final_status": "verified"}, "final_status"),
        ({"crashed": True}, "crashed"),
        ({"final_summary": "Identity verified."}, "simulated"),
    ],
)
def test_final_result_invariants(changes: dict[str, Any], message: str) -> None:
    data = doc_example(FinalResult) | changes
    with pytest.raises(ValidationError, match=message):
        FinalResult.model_validate(data)


def test_final_result_verification_source_must_be_simulated() -> None:
    data = doc_example(FinalResult)
    data["verification"]["source"] = "mock_connector_a"
    with pytest.raises(ValidationError, match="simulated"):
        FinalResult.model_validate(data)


def test_failed_crashed_result_is_valid() -> None:
    data = doc_example(FinalResult) | {
        "final_status": "failed",
        "status_reasons": ["INTERNAL:KeyError"],
        "automatic_approval_blocked": True,
        "crashed": True,
    }
    assert FinalResult.model_validate(data).crashed is True
