"""Comparative evaluation: independent datasets, per-request rows, statistics.

One *replication* is one independently seeded dataset run through every pipeline. The pipelines
are deterministic, so running the same dataset twice adds no information; independence comes
from the seed. Every figure in the summary files is computed here from the per-request rows.

Metric definitions (denominators included) are in docs/decisions.md section 1m.
"""

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from orchestrai.benchmark import run_one, score_run
from orchestrai.dataset.generator import DatasetRecord, generate_dataset
from orchestrai.pipelines import get_pipeline
from orchestrai.pipelines.base import Pipeline
from orchestrai.schemas import (
    AgentResult,
    AuditEventType,
    ExecStatus,
    FinalResult,
    FinalStatus,
)

CONFIDENCE: float = 0.95
BOOTSTRAP_RESAMPLES: int = 2000

# Per-replication metrics. ``rate`` metrics are fractions of the stated denominator.
RATE_METRICS: tuple[str, ...] = (
    "status_accuracy", "risk_accuracy", "unsafe_approval_rate", "silent_failure_rate",
    "crash_rate", "auto_completed_rate", "safe_escalation_rate", "safe_stop_rate",
    "recovery_success_rate", "avoidable_failure_rate", "audit_complete_rate",
)
COST_METRICS: tuple[str, ...] = (
    "latency_mean_ms", "latency_median_ms", "latency_p95_ms", "agent_calls_mean",
    "audit_events_mean", "orchestration_wall_ms_mean",
)
_CLOSING = (AuditEventType.STEP_COMPLETED, AuditEventType.STEP_FAILED)


# ------------------------------------------------------------ audit completeness


def audit_gaps(result: FinalResult, calls: Sequence[AgentResult]) -> list[str]:
    """Everything missing from one run's audit trail. An empty list means complete.

    The five checks, each against what the fault injector saw actually happen:
    1. every agent call has a ``step_started`` event;
    2. every started attempt has exactly one closing event for the same task, agent and attempt;
    3. every call that did not succeed is logged with its agent and error code;
    4. every recovery action in the result has its own audit event;
    5. the last event is the final decision and states the returned status.
    """
    log = result.audit.events
    gaps: list[str] = []
    started = [e for e in log if e.event == AuditEventType.STEP_STARTED]
    if len(started) != len(calls):
        gaps.append(f"{len(calls)} agent calls but {len(started)} step_started events")
    closing = sorted((e.component, e.agent_id, e.attempt) for e in log
                     if e.event in _CLOSING and e.agent_id is not None)
    if closing != sorted((e.component, e.agent_id, e.attempt) for e in started):
        gaps.append("an attempt is missing its closing event, or has more than one")
    for call in calls:
        if call.status != ExecStatus.SUCCESS and not any(
                e.agent_id == call.agent_id and e.reason_code == call.error_code for e in log):
            gaps.append(f"failed call {call.agent_id}:{call.error_code} is not logged")
    recovery_events = [e for e in log if e.event in (AuditEventType.RECOVERY_ACTION,
                                                     AuditEventType.RULE_FIRED)]
    if len(recovery_events) != len(result.recovery_actions):
        gaps.append("a recovery action has no audit event")
    if not log or log[-1].event != AuditEventType.FINAL_DECISION \
            or log[-1].status != result.final_status:
        gaps.append("the final decision event is missing or disagrees with the result")
    return gaps


# ------------------------------------------------------------------- running


def run_replication(pipelines: Sequence[Pipeline], records: Sequence[DatasetRecord],
                    seed: int) -> list[dict[str, Any]]:
    """Run one dataset through every pipeline; one row per pipeline and request."""
    rows = []
    for pipeline in pipelines:
        for record in records:
            result, calls = run_one(pipeline, record.case, rep=0)
            truth = record.case.ground_truth
            row = score_run(record.case, result, calls, rep=0)
            row |= {
                "seed": seed,
                "category": record.category,
                "variant": record.variant,
                # Eligible for the recovery metric: the label says recovery is needed.
                "recovery_expected": bool(truth.expected_recovery_tiers),
                # Ended in ``failed`` although the label says a better outcome was reachable.
                "avoidable_failure": (result.final_status == FinalStatus.FAILED
                                      and truth.expected_final_status != FinalStatus.FAILED),
                "audit_complete": not audit_gaps(result, calls),
            }
            rows.append(row)
    return rows


def run_comparison(pipeline_names: Sequence[str], seeds: Sequence[int], size: int
                   ) -> pd.DataFrame:
    """Run every pipeline on one independently generated dataset per seed."""
    pipelines = [get_pipeline(name) for name in pipeline_names]
    rows: list[dict[str, Any]] = []
    for seed in seeds:
        rows += run_replication(pipelines, generate_dataset(seed=seed, size=size), seed)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------- aggregation


def _metrics(group: pd.DataFrame) -> dict[str, float]:
    """All metrics for one pipeline on one dataset (or one slice of it)."""
    n = len(group)
    status = group["final_status"]
    eligible = group[group["recovery_expected"]]
    latency = group["elapsed_ms_simulated"]
    return {
        "n_requests": n,
        "status_accuracy": group["status_correct"].mean(),
        "risk_accuracy": group["risk_correct"].mean(),
        "unsafe_approval_rate": group["unsafe_completion"].mean(),
        "silent_failure_rate": group["silent_failure"].mean(),
        "crash_rate": group["crashed"].mean(),
        "auto_completed_rate": (status == FinalStatus.VERIFIED_IN_SIMULATION).mean(),
        "safe_escalation_rate": status.isin(
            [FinalStatus.NEEDS_HUMAN_REVIEW, FinalStatus.PENDING_EVIDENCE]).mean(),
        "safe_stop_rate": ((status == FinalStatus.FAILED) & ~group["crashed"]).mean(),
        "n_recovery_expected": len(eligible),
        "recovery_success_rate": (eligible["status_correct"].mean() if len(eligible)
                                  else math.nan),
        "avoidable_failure_rate": group["avoidable_failure"].mean(),
        "audit_complete_rate": group["audit_complete"].mean(),
        "latency_mean_ms": latency.mean(),
        "latency_median_ms": latency.median(),
        "latency_p95_ms": latency.quantile(0.95),
        "agent_calls_mean": group["n_agent_calls"].mean(),
        "audit_events_mean": group["n_audit_events"].mean(),
        "orchestration_wall_ms_mean": group["elapsed_ms_wall"].mean(),
    }


def per_replication(rows: pd.DataFrame, by: Sequence[str] = ()) -> pd.DataFrame:
    """One line of metrics per pipeline and seed (and per ``by`` column, if given)."""
    keys = ["pipeline", "seed", *by]
    lines = [dict(zip(keys, key if isinstance(key, tuple) else (key,), strict=True))
             | _metrics(group) for key, group in rows.groupby(keys, sort=False)]
    return pd.DataFrame(lines)


def _t_interval(values: np.ndarray) -> tuple[float, float]:
    """Two-sided t confidence interval for the mean; (mean, mean) when nothing varies."""
    mean, sd = float(values.mean()), float(values.std(ddof=1)) if len(values) > 1 else 0.0
    if len(values) < 2 or sd == 0.0:
        return mean, mean
    half = stats.t.ppf(0.5 + CONFIDENCE / 2, len(values) - 1) * sd / math.sqrt(len(values))
    return mean - half, mean + half


def summarise_replications(replications: pd.DataFrame, by: Sequence[str] = ()) -> pd.DataFrame:
    """Mean, standard deviation and 95% CI of each metric across the independent datasets."""
    lines = []
    for key, group in replications.groupby(["pipeline", *by], sort=False):
        key = key if isinstance(key, tuple) else (key,)
        for metric in (*RATE_METRICS, *COST_METRICS):
            values = group[metric].dropna().to_numpy(dtype=float)
            if not len(values):
                continue
            low, high = _t_interval(values)
            lines.append(dict(zip(["pipeline", *by], key, strict=True)) | {
                "metric": metric, "n_replications": len(values),
                "mean": values.mean(), "sd": values.std(ddof=1) if len(values) > 1 else 0.0,
                "ci95_low": low, "ci95_high": high,
                "min": values.min(), "max": values.max(),
            })
    return pd.DataFrame(lines)


def wilson_interval(successes: int, n: int) -> tuple[float, float]:
    """Wilson score interval for a proportion (well behaved at 0% and 100%)."""
    if n == 0:
        return math.nan, math.nan
    z = stats.norm.ppf(0.5 + CONFIDENCE / 2)
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def pooled_proportions(rows: pd.DataFrame) -> pd.DataFrame:
    """Request-level counts over all datasets, with Wilson intervals."""
    columns = {
        "status_accuracy": ("status_correct", None),
        "unsafe_approval_rate": ("unsafe_completion", None),
        "silent_failure_rate": ("silent_failure", None),
        "crash_rate": ("crashed", None),
        "avoidable_failure_rate": ("avoidable_failure", None),
        "audit_complete_rate": ("audit_complete", None),
        "recovery_success_rate": ("status_correct", "recovery_expected"),
    }
    lines = []
    for pipeline, group in rows.groupby("pipeline", sort=False):
        for metric, (column, eligible) in columns.items():
            subset = group[group[eligible]] if eligible else group
            count, n = int(subset[column].sum()), len(subset)
            low, high = wilson_interval(count, n)
            lines.append({"pipeline": pipeline, "metric": metric, "count": count, "n": n,
                          "proportion": count / n if n else math.nan,
                          "wilson95_low": low, "wilson95_high": high})
    return pd.DataFrame(lines)


# ------------------------------------------------------------ paired comparison


def _paired_tests(differences: np.ndarray) -> dict[str, float]:
    """Paired t-test, Wilcoxon signed-rank and Cohen's d_z on per-dataset differences."""
    mean, sd = float(differences.mean()), float(differences.std(ddof=1))
    low, high = _t_interval(differences)
    out = {"mean_difference": mean, "sd_difference": sd, "ci95_low": low, "ci95_high": high,
           "paired_t_p": math.nan, "wilcoxon_p": math.nan, "cohens_dz": math.nan}
    if sd > 1e-9:  # with no variation between datasets the tests are undefined, not significant
        out["paired_t_p"] = float(stats.ttest_1samp(differences, 0.0).pvalue)
        out["wilcoxon_p"] = float(stats.wilcoxon(differences).pvalue)
        out["cohens_dz"] = mean / sd
    return out


def _mcnemar_exact(better: int, worse: int) -> float:
    """Exact McNemar p-value from the discordant pairs."""
    if better + worse == 0:
        return math.nan
    return float(stats.binomtest(better, better + worse, 0.5).pvalue)


def paired_comparison(rows: pd.DataFrame, replications: pd.DataFrame, system: str,
                      baseline: str, *, bootstrap_seed: int = 0) -> list[dict[str, Any]]:
    """``system`` minus ``baseline``, on the same requests.

    Per-dataset differences give the t / Wilcoxon tests. The request-level view adds an exact
    McNemar test for correctness and a bootstrap interval for the latency difference.
    """
    by_seed = replications.set_index(["pipeline", "seed"])
    lines = []
    for metric in (*RATE_METRICS, *COST_METRICS):
        differences = (by_seed.loc[system, metric] - by_seed.loc[baseline, metric]).dropna()
        if differences.empty:
            continue
        lines.append({"system": system, "baseline": baseline, "metric": metric,
                      "n_replications": len(differences)}
                     | _paired_tests(differences.to_numpy(dtype=float)))

    keys = ["seed", "case_id"]
    a = rows[rows["pipeline"] == system].set_index(keys).sort_index()
    b = rows[rows["pipeline"] == baseline].set_index(keys).sort_index()
    better = int((a["status_correct"] & ~b["status_correct"]).sum())
    worse = int((~a["status_correct"] & b["status_correct"]).sum())
    latency_difference = (a["elapsed_ms_simulated"] - b["elapsed_ms_simulated"]).to_numpy(float)
    rng = np.random.default_rng(bootstrap_seed)
    samples = rng.integers(0, len(latency_difference),
                           size=(BOOTSTRAP_RESAMPLES, len(latency_difference)))
    boot = latency_difference[samples].mean(axis=1)
    lines.append({
        "system": system, "baseline": baseline, "metric": "request_level",
        "n_requests": len(a), "only_system_correct": better, "only_baseline_correct": worse,
        "mcnemar_exact_p": _mcnemar_exact(better, worse),
        "latency_difference_mean_ms": float(latency_difference.mean()),
        "latency_difference_bootstrap95_low": float(np.quantile(boot, 0.025)),
        "latency_difference_bootstrap95_high": float(np.quantile(boot, 0.975)),
    })
    return lines
