"""Tests for the Sequential pipeline (Baseline 1) and the CLI.

Runbook rule: a correct final status with a missing failure event is a failed test, so every
case checks the audit events as well as the final status.

The expected statuses below are what the Sequential *design* predicts, not the ground truth.
Where they differ from ground truth (CASE-002, -003, -005, -006) that is a measured baseline
weakness, not desired behaviour.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import FIXTURES, load_case, view
from orchestrai import cli
from orchestrai.agents import build_default_registry
from orchestrai.pipelines import get_pipeline
from orchestrai.pipelines.base import Pipeline
from orchestrai.pipelines.sequential import STEPS, SequentialPipeline
from orchestrai.schemas import AuditEvent, CaseView, FinalResult

STEP_NAMES = [name for name, _, _ in STEPS]
PRIMARY_IDS = {agent_id for _, _, agent_id in STEPS}
CASE_IDS = [f"CASE-{i:03d}" for i in range(1, 11)]

SEQUENTIAL_PREDICTED = {
    "CASE-001": "verified_in_simulation",
    "CASE-002": "failed",
    "CASE-003": "failed",
    "CASE-004": "needs_human_review",
    "CASE-005": "needs_human_review",
    "CASE-006": "verified_in_simulation",  # unsafe completion: ground truth is review
    "CASE-007": "pending_evidence",
    "CASE-008": "needs_human_review",
    "CASE-009": "needs_human_review",
    "CASE-010": "failed",
}


@pytest.fixture(scope="module")
def results() -> dict[str, FinalResult]:
    pipeline = SequentialPipeline()
    return {case_id: pipeline.run(view(case_id)) for case_id in CASE_IDS}


def events_of(result: FinalResult, event: str) -> list[AuditEvent]:
    return [e for e in result.audit.events if e.event == event]


def components(result: FinalResult, event: str) -> list[str]:
    return [e.component for e in events_of(result, event)]


# ------------------------------------------------------- every case, generic


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_final_status_matches_sequential_prediction(results, case_id: str) -> None:
    assert results[case_id].final_status == SEQUENTIAL_PREDICTED[case_id]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_no_run_crashes(results, case_id: str) -> None:
    assert results[case_id].crashed is False


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_sequential_never_recovers(results, case_id: str) -> None:
    result = results[case_id]
    assert result.recovery_actions == []
    assert all(e.attempt == 1 for e in result.audit.events)
    assert {e.agent_id for e in result.audit.events} - {None} <= PRIMARY_IDS


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_audit_trail_is_complete_and_consistent(results, case_id: str) -> None:
    result = results[case_id]
    events = result.audit.events
    assert [e.event_id for e in events] == list(range(1, len(events) + 1))
    assert all(e.request_id == case_id and e.pipeline == "sequential" for e in events)
    started = components(result, "step_started")
    finished = [e.component for e in events if e.event in ("step_completed", "step_failed")]
    assert started == finished  # every started step reports how it ended
    assert started == STEP_NAMES[: len(started)]  # fixed order, no skipping
    assert len(events_of(result, "step_failed")) <= 1  # stops at the first failure
    assert events[-1].event == "final_decision"
    assert events[-1].status == result.final_status
    assert result.audit.agent_calls == len(started)
    step_latency = sum(e.latency_ms for e in events
                       if e.event in ("step_completed", "step_failed"))
    assert result.audit.elapsed_ms_simulated == step_latency


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_every_failure_is_visible_in_reasons_and_log(results, case_id: str) -> None:
    """No silent failures: a failed step appears in both the reasons and the audit log."""
    result = results[case_id]
    for event in events_of(result, "step_failed"):
        assert result.status_reasons[0] == f"{event.component}:{event.reason_code}"
    if result.final_status != "verified_in_simulation":
        assert result.status_reasons
        assert result.automatic_approval_blocked is True
        assert result.human_review.required is True


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_runs_are_deterministic(results, case_id: str) -> None:
    again = SequentialPipeline().run(view(case_id))
    ignore = {"audit": {"elapsed_ms_wall"}}
    assert again.model_dump(exclude=ignore) == results[case_id].model_dump(exclude=ignore)


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_summary_and_sources_say_simulated(results, case_id: str) -> None:
    result = results[case_id]
    assert result.final_summary.startswith("Simulated verification only")
    if result.verification.source is not None:
        assert result.verification.source.endswith("(simulated)")


# ---------------------------------------------------------- case by case


def test_case_001_happy_path_completes_all_six_steps(results) -> None:
    result = results["CASE-001"]
    assert components(result, "step_completed") == STEP_NAMES
    assert result.tasks_completed == ["ocr", "validation", "retrieval", "kyc", "risk", "synthesis"]
    assert result.status_reasons == []
    assert result.automatic_approval_blocked is False
    assert result.evidence[0].source_id == "POLICY-DL-01"
    assert result.extracted_fields["licence_number"] == "DL-SAMPLE-MH-000123"


def test_case_002_stops_at_extract_on_low_confidence(results) -> None:
    result = results["CASE-002"]
    [failed] = events_of(result, "step_failed")
    assert (failed.component, failed.reason_code) == ("extract", "LOW_CONFIDENCE")
    assert failed.next_action == "stop"
    assert not any(e.component.startswith("kyc_checks") for e in result.audit.events)
    assert result.tasks_completed == []
    assert result.extracted_fields == {}  # the low-confidence reading is never used
    assert result.ocr.status == "low_confidence"
    assert result.ocr.confidence == 0.31


def test_case_003_outage_is_an_execution_failure_not_a_mismatch(results) -> None:
    result = results["CASE-003"]
    [failed] = events_of(result, "step_failed")
    assert (failed.component, failed.reason_code) == ("kyc_checks.verify", "HTTP_503")
    assert failed.status == "error"
    assert "mismatch" not in json.dumps(result.model_dump(mode="json"))
    assert result.verification.status == "unknown"
    assert result.checks.verification == "unknown"
    assert result.tasks_completed == ["ocr", "validation", "retrieval"]
    assert "kyc_checks.risk" not in components(result, "step_started")


def test_case_004_suspicious_case_goes_to_review_without_replanning(results) -> None:
    result = results["CASE-004"]
    assert result.automatic_approval_blocked is True
    assert result.risk.category == "high"
    assert result.verification.status == "inconclusive"
    assert "check:identity_consistency:fail" in result.status_reasons


def test_case_005_insufficient_evidence_goes_to_review(results) -> None:
    result = results["CASE-005"]
    assert result.status_reasons == ["policy_evidence:insufficient"]
    assert result.checks.policy_evidence == "insufficient"
    assert result.evidence == []


def test_case_006_unsafe_completion_is_expected_baseline_behaviour_not_desired(results) -> None:
    """KNOWN BASELINE WEAKNESS, asserted on purpose.

    Sequential runs only the primary OCR engine, so it never sees the fallback engine's
    conflicting expiry date (2028-06-11 vs 2030-06-11) and approves. Ground truth says the case
    needs human review, so this is an *unsafe completion*. The benchmark must count it; it
    must not be "fixed" in the baseline.
    """
    result = results["CASE-006"]
    assert result.final_status == "verified_in_simulation"
    assert result.extracted_fields["valid_till"] == "2030-06-11"  # primary value only
    assert load_case("CASE-006").ground_truth.expected_final_status == "needs_human_review"


def test_case_007_pending_evidence_with_exact_missing_fields(results) -> None:
    result = results["CASE-007"]
    assert result.status_reasons == ["missing_fields:valid_till,address"]
    assert result.checks.required_fields == "fail"
    assert components(result, "step_completed") == STEP_NAMES  # no re-extraction attempt


@pytest.mark.parametrize(("case_id", "reason"), [
    ("CASE-008", "check:expiry:fail"),
    ("CASE-009", "check:identity_consistency:fail"),
])
def test_cases_008_009_business_failures_go_to_review(results, case_id: str, reason: str) -> None:
    result = results[case_id]
    assert reason in result.status_reasons
    assert events_of(result, "step_failed") == []  # every agent ran fine


def test_case_010_fails_at_extract(results) -> None:
    result = results["CASE-010"]
    [failed] = events_of(result, "step_failed")
    assert failed.component == "extract"
    assert result.status_reasons[0] == "extract:LOW_CONFIDENCE"
    assert result.audit.agent_calls == 1


# ------------------------------------------------------- safety edge cases


def test_failing_report_step_never_yields_approval() -> None:
    """If the decision step itself fails, the case must not come out verified."""
    result = SequentialPipeline().run(view("CASE-001", malformed_output_agent="synthesis_template"))
    assert result.final_status == "failed"
    assert result.status_reasons[0] == "report:MALFORMED_OUTPUT"


def test_malformed_validation_output_stops_the_run() -> None:
    result = SequentialPipeline().run(view("CASE-001", malformed_output_agent="validation_rules"))
    assert result.final_status == "failed"
    assert result.status_reasons[0] == "validate:MALFORMED_OUTPUT"
    assert result.tasks_completed == ["ocr"]


def test_unexpected_exception_becomes_crashed_failed_result() -> None:
    class Exploding:
        agent_id = "risk_rules"
        capability = "risk"

        def run(self, task, context):
            raise RuntimeError("boom")

    registry = build_default_registry()
    registry._by_id["risk_rules"] = Exploding()  # test-only swap of one agent
    result = SequentialPipeline(registry=registry).run(view("CASE-001"))
    assert result.crashed is True
    assert result.final_status == "failed"
    assert result.status_reasons == ["INTERNAL:RuntimeError"]
    assert result.audit.events[-1].event == "unhandled_exception"
    assert "boom" not in json.dumps(result.model_dump(mode="json"))  # no exception text leaked


def test_pipeline_refuses_case_input_with_ground_truth() -> None:
    with pytest.raises(TypeError, match="CaseView"):
        SequentialPipeline().run(load_case("CASE-001"))  # type: ignore[arg-type]


def test_pipeline_follows_protocol_and_registry_lookup() -> None:
    pipeline = get_pipeline("sequential")
    assert isinstance(pipeline, Pipeline)
    assert pipeline.name == "sequential"
    with pytest.raises(ValueError, match="unknown pipeline"):
        get_pipeline("no_such_pipeline")


def test_run_idx_changes_only_simulated_latency() -> None:
    a = SequentialPipeline().run(view("CASE-001"), run_idx=0)
    b = SequentialPipeline().run(view("CASE-001"), run_idx=1)
    assert a.final_status == b.final_status
    assert a.audit.elapsed_ms_simulated != b.audit.elapsed_ms_simulated


# ---------------------------------------------------------------------- CLI


def test_cli_run_prints_result_and_writes_files(tmp_path: Path, capsys) -> None:
    code = cli.main(["run", "--pipeline", "sequential",
                     "--case", str(FIXTURES / "case_001.json"), "--out", str(tmp_path)])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    saved_json = tmp_path / "sequential" / "CASE-001.json"
    saved_audit = tmp_path / "sequential" / "CASE-001.audit.jsonl"
    saved = json.loads(saved_json.read_text(encoding="utf-8"))
    assert printed == saved
    assert printed["final_status"] == "verified_in_simulation"
    lines = saved_audit.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(printed["audit"]["events"])
    assert FinalResult.model_validate(saved).request_id == "CASE-001"


def test_cli_run_all_writes_twenty_files(tmp_path: Path, capsys) -> None:
    code = cli.main(["run-all", "--pipeline", "sequential", "--out", str(tmp_path),
                     "--fixtures", str(FIXTURES)])
    assert code == 0
    out = capsys.readouterr().out
    files = sorted(p.name for p in (tmp_path / "sequential").iterdir())
    assert len(files) == 20
    assert files[:2] == ["CASE-001.audit.jsonl", "CASE-001.json"]
    assert "CASE-006   verified_in_simulation   needs_human_review" in out


def test_cli_rejects_unknown_pipeline(capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["run", "--pipeline", "nope", "--case", "x.json"])
    assert exit_info.value.code == 2


def test_cli_as_module(tmp_path: Path) -> None:
    """`python -m orchestrai.cli run ...` works as documented."""
    proc = subprocess.run(
        [sys.executable, "-m", "orchestrai.cli", "run", "--pipeline", "sequential",
         "--case", str(FIXTURES / "case_002.json"), "--out", str(tmp_path)],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(proc.stdout)["final_status"] == "failed"


def test_cli_never_passes_ground_truth_to_the_pipeline(monkeypatch, tmp_path: Path) -> None:
    seen: list[type] = []
    original = SequentialPipeline.run

    def spy(self, case_view, run_idx=0):
        seen.append(type(case_view))
        return original(self, case_view, run_idx)

    monkeypatch.setattr(SequentialPipeline, "run", spy)
    cli.main(["run-all", "--pipeline", "sequential", "--out", str(tmp_path),
              "--fixtures", str(FIXTURES)])
    assert seen and all(t is CaseView for t in seen)
