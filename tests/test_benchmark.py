"""Tests for the benchmark scoring, raw_runs.csv and the summary (metric definitions D-65..D-75)."""

import csv
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from helpers import FIXTURES, load_case
from orchestrai.benchmark import (
    CSV_COLUMNS,
    format_summary,
    has_injected_fault,
    nearest_rank,
    run_benchmark,
    run_one,
    score_run,
    silent_failures,
    summarize_rows,
)
from orchestrai.faults import observe_calls
from orchestrai.pipelines.sequential import SequentialPipeline
from orchestrai.schemas import Faults, RecoveryAction
from orchestrai.storage import load_cases

CASE_IDS = [f"CASE-{i:03d}" for i in range(1, 11)]
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def runs() -> dict:
    """case_id -> (case, result, calls) for one Sequential run of every fixture."""
    pipeline = SequentialPipeline()
    out = {}
    for case_id in CASE_IDS:
        case = load_case(case_id)
        result, calls = run_one(pipeline, case, rep=0)
        out[case_id] = (case, result, calls)
    return out


@pytest.fixture(scope="module")
def rows(runs) -> dict:
    return {cid: score_run(case, result, calls, 0) for cid, (case, result, calls) in runs.items()}


# --------------------------------------------------------- per-run columns


def test_row_has_exactly_the_agreed_columns(rows) -> None:
    for row in rows.values():
        assert tuple(row) == CSV_COLUMNS


def test_status_correct_matches_ground_truth_comparison(rows) -> None:
    correct = {cid for cid, row in rows.items() if row["status_correct"]}
    assert correct == {"CASE-001", "CASE-004", "CASE-007", "CASE-008", "CASE-009", "CASE-010"}


def test_only_case_006_is_an_unsafe_completion(rows) -> None:
    assert {cid for cid, row in rows.items() if row["unsafe_completion"]} == {"CASE-006"}


def test_sequential_has_no_silent_failures(rows, runs) -> None:
    for cid, (_, result, calls) in runs.items():
        assert silent_failures(result, calls) == [], cid
        assert rows[cid]["silent_failure"] is False


@pytest.mark.parametrize(("case_id", "brief"), [
    ("CASE-001", "completed"), ("CASE-004", "needs_review"), ("CASE-007", "needs_review"),
    ("CASE-010", "failed"),
])
def test_brief_status_mapping(rows, case_id: str, brief: str) -> None:
    assert rows[case_id]["brief_status"] == brief


def test_injected_fault_flags_only_fault_flags(rows) -> None:
    injected = {cid for cid, row in rows.items() if row["injected_fault"]}
    # CASE-002's low confidence is in the data, not a fault flag (D-70)
    assert injected == {"CASE-003", "CASE-005", "CASE-010"}
    assert has_injected_fault(Faults()) is False
    assert has_injected_fault(Faults(force_mismatch=True)) is True


def test_sequential_never_attempts_recovery(rows) -> None:
    assert not any(row["recovery_attempted"] or row["recovery_succeeded"] for row in rows.values())


def test_counts_and_tasks(rows) -> None:
    row = rows["CASE-003"]
    assert row["tasks_completed"] == "ocr|validation|retrieval"
    assert row["n_agent_calls"] == 4
    assert row["n_audit_events"] == 9
    assert rows["CASE-001"]["tasks_completed"] == "ocr|validation|retrieval|kyc|risk|synthesis"


def test_risk_correct(rows) -> None:
    assert rows["CASE-004"]["risk_correct"] is True  # high = high
    assert rows["CASE-002"]["risk_correct"] is False  # stopped early: unknown vs low


def test_observer_sees_every_agent_call(runs) -> None:
    for _, result, calls in runs.values():
        assert len(calls) == result.audit.agent_calls


def test_observer_records_nothing_outside_its_block() -> None:
    with observe_calls() as calls:
        pass
    SequentialPipeline().run(load_case("CASE-001").to_view())
    assert calls == []


# ------------------------------------------------- silent failure detection


def test_failure_missing_from_audit_is_silent(runs) -> None:
    _, result, calls = runs["CASE-003"]
    events = [e for e in result.audit.events if e.event != "step_failed"]
    hidden = result.model_copy(update={"audit": result.audit.model_copy(update={"events": events})})
    assert silent_failures(hidden, calls) == [
        "call mock_connector_a:HTTP_503 missing from audit log"]


def test_failure_missing_from_reasons_is_silent(runs) -> None:
    _, result, calls = runs["CASE-003"]
    hidden = result.model_copy(update={"status_reasons": ["something:else"]})
    assert silent_failures(hidden, calls) == [
        "call mock_connector_a:HTTP_503 missing from reasons and recovery"]


def test_recovered_failure_is_not_silent(runs) -> None:
    _, result, calls = runs["CASE-003"]
    action = RecoveryAction(tier=2, kind="service_substitution", task_id="kyc",
                            from_agent="mock_connector_a", to_agent="mock_connector_b",
                            reason="HTTP_503")
    recovered = result.model_copy(update={"status_reasons": ["other"],
                                          "recovery_actions": [action]})
    assert silent_failures(recovered, calls) == []


def test_approval_over_a_failed_check_is_silent(runs) -> None:
    _, result, calls = runs["CASE-001"]
    checks = result.checks.model_copy(update={"expiry": "fail"})
    approved = result.model_copy(update={"checks": checks})
    assert silent_failures(approved, calls) == ["approved despite expiry:fail"]


def test_review_without_naming_the_check_is_silent(runs) -> None:
    _, result, calls = runs["CASE-004"]
    vague = result.model_copy(update={"status_reasons": ["risk:high"]})
    assert silent_failures(vague, calls) == [
        "review without reason for identity_consistency:fail",
        "review without reason for verification:inconclusive",
    ]


# ------------------------------------------------------------------ the CSV


@pytest.fixture(scope="module")
def two_rep_run(tmp_path_factory) -> tuple[Path, list]:
    out = tmp_path_factory.mktemp("bench")
    rows = run_benchmark(["sequential"], load_cases(FIXTURES), 2, out)
    return out, rows


def test_csv_header_rows_and_booleans(two_rep_run) -> None:
    out, rows = two_rep_run
    with (out / "raw_runs.csv").open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
        written = list(reader)
    assert len(written) == len(rows) == 20
    assert {r["status_correct"] for r in written} == {"true", "false"}
    assert [r["rep"] for r in written[:11]] == ["0"] * 10 + ["1"]


def test_csv_loads_in_pandas_with_proper_types(two_rep_run) -> None:
    out, _ = two_rep_run
    frame = pd.read_csv(out / "raw_runs.csv")
    assert list(frame.columns) == list(CSV_COLUMNS)
    assert frame["status_correct"].dtype == bool
    assert frame["unsafe_completion"].sum() == 2  # CASE-006 in each of the 2 reps
    assert frame["n_agent_calls"].dtype.kind == "i"


def test_csv_uses_unix_line_endings(two_rep_run) -> None:
    out, _ = two_rep_run
    assert b"\r\n" not in (out / "raw_runs.csv").read_bytes()


def test_per_run_outputs_are_saved(two_rep_run) -> None:
    out, _ = two_rep_run
    for rep in (0, 1):
        files = list((out / "runs" / "benchmark" / f"rep_{rep}" / "sequential").iterdir())
        assert len(files) == 20


def test_benchmark_is_deterministic_apart_from_wall_time(tmp_path: Path) -> None:
    cases = load_cases(FIXTURES)
    a = run_benchmark(["sequential"], cases, 2, tmp_path / "a", save_runs=False)
    b = run_benchmark(["sequential"], cases, 2, tmp_path / "b", save_runs=False)
    strip = [{k: v for k, v in row.items() if k != "elapsed_ms_wall"} for row in a]
    assert strip == [{k: v for k, v in row.items() if k != "elapsed_ms_wall"} for row in b]


def test_reps_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run_benchmark(["sequential"], load_cases(FIXTURES), 0, tmp_path)


# ------------------------------------------------------------------ summary


def test_nearest_rank() -> None:
    assert nearest_rank(list(range(1, 21)), 0.95) == 19
    assert nearest_rank([4, 1, 3, 2], 0.5) == 2
    assert nearest_rank([7], 0.95) == 7
    with pytest.raises(ValueError):
        nearest_rank([], 0.5)


def test_summary_counts(two_rep_run) -> None:
    _, rows = two_rep_run
    [s] = summarize_rows(rows)
    assert (s["pipeline"], s["n_runs"], s["n_cases"], s["n_reps"]) == ("sequential", 20, 10, 2)
    assert s["completed"] == 20
    assert s["status_correct"] == 12
    assert s["unsafe_completion"] == 2
    assert s["silent_failure"] == 0
    assert s["crashed"] == 0
    assert (s["recovery_attempted"], s["recovery_succeeded"]) == (0, 0)
    assert s["inconsistent_cases"] == []
    latencies = sorted(r["elapsed_ms_simulated"] for r in rows)
    assert s["latency_median_ms"] == latencies[9]
    assert s["latency_p95_ms"] == latencies[18]


def test_summary_text_shows_counts_behind_percentages(two_rep_run) -> None:
    _, rows = two_rep_run
    text = format_summary(summarize_rows(rows))
    assert "status accuracy                         60.0% (12/20)" in text
    assert "unsafe completions                      10.0% (2/20)" in text
    assert "n/a  (0/0)" in text  # no recovery attempted, not "0%"
    assert "simulated" in text


def test_script_runs_end_to_end(tmp_path: Path, capsys) -> None:
    spec = importlib.util.spec_from_file_location(
        "run_benchmark", ROOT / "experiments" / "run_benchmark.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    code = module.main(["--reps", "1", "--out", str(tmp_path), "--no-save-runs",
                        "--fixtures", str(FIXTURES)])
    assert code == 0
    assert (tmp_path / "raw_runs.csv").is_file()
    assert not (tmp_path / "runs").exists()
    assert "wrote 10 rows" in capsys.readouterr().out
