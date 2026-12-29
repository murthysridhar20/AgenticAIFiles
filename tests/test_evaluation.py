"""Tests for the comparative evaluation: audit completeness, aggregation and statistics."""

import math

import pandas as pd
import pytest

from helpers import load_case
from orchestrai.benchmark import run_one
from orchestrai.dataset.generator import generate_dataset
from orchestrai.evaluation import (
    audit_gaps,
    paired_comparison,
    per_replication,
    pooled_proportions,
    run_comparison,
    run_replication,
    summarise_replications,
    wilson_interval,
)
from orchestrai.pipelines import PIPELINES, get_pipeline
from orchestrai.schemas import AuditEventType, FinalResult

NAMES = ("sequential", "rule_based", "orchestrai")


@pytest.fixture(scope="module")
def rows() -> pd.DataFrame:
    return run_comparison(NAMES, seeds=[1, 2, 3], size=200)


@pytest.mark.parametrize("name", sorted(PIPELINES))
@pytest.mark.parametrize("case_id", ["CASE-001", "CASE-003", "CASE-006", "CASE-010"])
def test_audit_trail_of_every_pipeline_is_complete(name: str, case_id: str) -> None:
    result, calls = run_one(get_pipeline(name), load_case(case_id), rep=0)
    assert audit_gaps(result, calls) == []


def _without(result: FinalResult, event: AuditEventType) -> FinalResult:
    kept = [e for e in result.audit.events if e.event != event]
    audit = result.audit.model_copy(update={"events": kept})
    return result.model_copy(update={"audit": audit})


@pytest.mark.parametrize("removed", [
    AuditEventType.STEP_STARTED, AuditEventType.STEP_FAILED, AuditEventType.RECOVERY_ACTION,
    AuditEventType.FINAL_DECISION,
])
def test_audit_gaps_notices_a_removed_event(removed: AuditEventType) -> None:
    result, calls = run_one(get_pipeline("orchestrai"), load_case("CASE-003"), rep=0)
    assert audit_gaps(_without(result, removed), calls) != []


def test_one_row_per_pipeline_and_request(rows: pd.DataFrame) -> None:
    assert len(rows) == 3 * 3 * 200
    assert not rows.duplicated(["pipeline", "seed", "case_id"]).any()
    assert set(rows["category"]) == {"normal", "ocr_issue", "identity_mismatch",
                                     "missing_fields", "retrieval_issue", "service_failure",
                                     "conflicting_outputs"}


def test_all_pipelines_see_the_same_requests(rows: pd.DataFrame) -> None:
    per_pipeline = [set(map(tuple, group[["seed", "case_id", "expected_final_status"]].values))
                    for _, group in rows.groupby("pipeline")]
    assert per_pipeline[0] == per_pipeline[1] == per_pipeline[2]


def test_metrics_are_recomputable_from_the_rows(rows: pd.DataFrame) -> None:
    replications = per_replication(rows)
    line = replications[(replications.pipeline == "rule_based") & (replications.seed == 2)].iloc[0]
    mine = rows[(rows.pipeline == "rule_based") & (rows.seed == 2)]
    assert line["status_accuracy"] == pytest.approx(mine["status_correct"].mean())
    eligible = mine[mine["recovery_expected"]]
    assert line["recovery_success_rate"] == pytest.approx(eligible["status_correct"].mean())
    assert line["latency_mean_ms"] == pytest.approx(mine["elapsed_ms_simulated"].mean())
    shares = line[["auto_completed_rate", "safe_escalation_rate", "safe_stop_rate",
                   "crash_rate"]].sum()
    assert shares == pytest.approx(1.0)  # every request ends in exactly one terminal class


def test_summary_interval_contains_the_mean(rows: pd.DataFrame) -> None:
    summary = summarise_replications(per_replication(rows))
    assert (summary["ci95_low"] <= summary["mean"] + 1e-12).all()
    assert (summary["mean"] <= summary["ci95_high"] + 1e-12).all()
    assert set(summary["n_replications"]) == {3}


def test_wilson_interval_is_sane_at_the_extremes() -> None:
    low, high = wilson_interval(0, 1000)
    assert low < 1e-12 and 0.003 < high < 0.004  # zero observed is not "zero possible"
    low, high = wilson_interval(1000, 1000)
    assert high > 1 - 1e-12 and 0.996 < low < 0.997
    assert all(math.isnan(v) for v in wilson_interval(0, 0))


def test_pooled_counts_match_the_rows(rows: pd.DataFrame) -> None:
    pooled = pooled_proportions(rows).set_index(["pipeline", "metric"])
    assert pooled.loc[("sequential", "status_accuracy"), "count"] == \
        rows[rows.pipeline == "sequential"]["status_correct"].sum()
    assert pooled.loc[("orchestrai", "recovery_success_rate"), "n"] == \
        rows[(rows.pipeline == "orchestrai") & rows.recovery_expected].shape[0]


def test_paired_comparison_reports_untestable_differences_as_nan(rows: pd.DataFrame) -> None:
    lines = pd.DataFrame(paired_comparison(rows, per_replication(rows), "orchestrai",
                                           "rule_based")).set_index("metric")
    # No crash in either pipeline: nothing varies, so no test is claimed.
    assert math.isnan(lines.loc["crash_rate", "paired_t_p"])
    assert lines.loc["latency_mean_ms", "mean_difference"] > 0  # OrchestrAI costs more time
    assert lines.loc["latency_mean_ms", "paired_t_p"] < 0.05
    request = lines.loc["request_level"]
    assert request["only_baseline_correct"] == 0 and request["only_system_correct"] > 0
    assert request["latency_difference_bootstrap95_low"] > 0


def test_replication_is_reproducible() -> None:
    pipelines = [get_pipeline("orchestrai")]
    records = generate_dataset(seed=7, size=50)
    first = pd.DataFrame(run_replication(pipelines, records, 7)).drop(columns="elapsed_ms_wall")
    second = pd.DataFrame(run_replication(pipelines, records, 7)).drop(columns="elapsed_ms_wall")
    pd.testing.assert_frame_equal(first, second)
