"""Benchmark scoring: one ``raw_runs.csv`` row per pipeline x case x repetition, plus a summary.

Metric definitions are fixed in docs/decisions.md (D-65..D-75) and were written before any
results existed. Ground truth is used here, for scoring only: pipelines still receive only the
``CaseView``. Agent calls are recorded by the fault injector (``faults.observe_calls``), so
silent failures are judged against what really happened, not against the pipeline's own log.
"""

import csv
import math
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from orchestrai import config
from orchestrai.faults import observe_calls
from orchestrai.pipelines import get_pipeline
from orchestrai.pipelines.base import Pipeline
from orchestrai.schemas import (
    AgentResult,
    CaseInput,
    CheckResult,
    EvidenceStatus,
    ExecStatus,
    Faults,
    FinalResult,
    FinalStatus,
    VerifyResult,
)
from orchestrai.storage import save_result

# The column contract proposed to the second intern (A-7). Order matters for the CSV header.
CSV_COLUMNS: tuple[str, ...] = (
    "pipeline", "case_id", "rep",
    "final_status", "expected_final_status", "status_correct", "brief_status",
    "risk_category", "expected_risk", "risk_correct",
    "crashed", "unsafe_completion", "silent_failure", "injected_fault",
    "recovery_attempted", "recovery_succeeded",
    "n_agent_calls", "n_audit_events", "elapsed_ms_simulated", "elapsed_ms_wall",
    "tasks_completed",
)

BRIEF_STATUS: dict[FinalStatus, str] = {
    FinalStatus.VERIFIED_IN_SIMULATION: "completed",
    FinalStatus.NEEDS_HUMAN_REVIEW: "needs_review",
    FinalStatus.PENDING_EVIDENCE: "needs_review",
    FinalStatus.FAILED: "failed",
}


# ------------------------------------------------------------------- per run


def non_ok_checks(result: FinalResult) -> list[tuple[str, str]]:
    """Checks in the result that are not positively OK, as (name, value) pairs."""
    checks = result.checks
    found = [
        (name, str(value))
        for name, value in (
            ("required_fields", checks.required_fields),
            ("format", checks.format),
            ("expiry", checks.expiry),
            ("identity_consistency", checks.identity_consistency),
        )
        if value != CheckResult.PASS
    ]
    if checks.verification != VerifyResult.MATCH:
        found.append(("verification", str(checks.verification)))
    if checks.policy_evidence != EvidenceStatus.FOUND:
        found.append(("policy_evidence", str(checks.policy_evidence)))
    return found


def silent_failures(result: FinalResult, calls: Sequence[AgentResult]) -> list[str]:
    """Every failure the run did not report (D-69). An empty list means no silent failure."""
    problems: list[str] = []
    reasons = result.status_reasons
    for call in calls:
        if call.status == ExecStatus.SUCCESS:
            continue
        code = str(call.error_code)
        logged = any(e.agent_id == call.agent_id and e.reason_code == call.error_code
                     for e in result.audit.events)
        explained = any(code in reason for reason in reasons)
        recovered = any(a.from_agent == call.agent_id for a in result.recovery_actions)
        if not logged:
            problems.append(f"call {call.agent_id}:{code} missing from audit log")
        if not (explained or recovered):
            problems.append(f"call {call.agent_id}:{code} missing from reasons and recovery")
    for name, value in non_ok_checks(result):
        if result.final_status == FinalStatus.VERIFIED_IN_SIMULATION:
            problems.append(f"approved despite {name}:{value}")
        elif (result.final_status == FinalStatus.NEEDS_HUMAN_REVIEW
              and not any(name in reason for reason in reasons)):
            problems.append(f"review without reason for {name}:{value}")
    return problems


def has_injected_fault(faults: Faults) -> bool:
    """True if any fault flag differs from its default (D-70)."""
    return faults != Faults()


def score_run(case: CaseInput, result: FinalResult, calls: Sequence[AgentResult],
              rep: int) -> dict[str, Any]:
    """One ``raw_runs.csv`` row for one run."""
    truth = case.ground_truth
    status_correct = result.final_status == truth.expected_final_status
    attempted = bool(result.recovery_actions)
    return {
        "pipeline": str(result.pipeline),
        "case_id": case.case_id,
        "rep": rep,
        "final_status": str(result.final_status),
        "expected_final_status": str(truth.expected_final_status),
        "status_correct": status_correct,
        "brief_status": BRIEF_STATUS[result.final_status],
        "risk_category": str(result.risk.category),
        "expected_risk": str(truth.risk_category),
        "risk_correct": result.risk.category == truth.risk_category,
        "crashed": result.crashed,
        "unsafe_completion": (result.final_status == FinalStatus.VERIFIED_IN_SIMULATION
                              and truth.expected_final_status
                              != FinalStatus.VERIFIED_IN_SIMULATION),
        "silent_failure": bool(silent_failures(result, calls)),
        "injected_fault": has_injected_fault(case.faults),
        "recovery_attempted": attempted,
        "recovery_succeeded": attempted and status_correct and not result.crashed,
        "n_agent_calls": result.audit.agent_calls,
        "n_audit_events": len(result.audit.events),
        "elapsed_ms_simulated": result.audit.elapsed_ms_simulated,
        "elapsed_ms_wall": result.audit.elapsed_ms_wall,
        "tasks_completed": "|".join(str(t) for t in result.tasks_completed),
    }


def run_one(pipeline: Pipeline, case: CaseInput, rep: int
            ) -> tuple[FinalResult, list[AgentResult]]:
    """Run one case (as a CaseView) and record every agent call the injector saw."""
    with observe_calls() as calls:
        result = pipeline.run(case.to_view(), run_idx=rep)
    return result, list(calls)


def run_benchmark(
    pipeline_names: Sequence[str],
    cases: Sequence[CaseInput],
    reps: int,
    out_dir: Path,
    *,
    save_runs: bool = True,
) -> list[dict[str, Any]]:
    """Run every pipeline x case x repetition; write ``<out_dir>/raw_runs.csv``; return the rows."""
    if reps < 1:
        raise ValueError("reps must be at least 1")
    rows = []
    for name in pipeline_names:
        pipeline = get_pipeline(name)
        for rep in range(reps):
            for case in cases:
                result, calls = run_one(pipeline, case, rep)
                if save_runs:
                    save_result(result, out_dir / "runs" / "benchmark" / f"rep_{rep}")
                rows.append(score_run(case, result, calls, rep))
    write_csv(rows, out_dir / "raw_runs.csv")
    return rows


def _cell(value: Any) -> Any:
    return ("true" if value else "false") if isinstance(value, bool) else value


def write_csv(rows: Iterable[dict[str, Any]], path: Path) -> Path:
    """Write rows with the agreed column order; booleans as ``true``/``false``; ``\\n`` endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _cell(row[key]) for key in CSV_COLUMNS})
    return path


# ------------------------------------------------------------------- summary


def nearest_rank(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile: the value at rank ceil(q * n) of the sorted values (D-73)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def summarize_rows(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-pipeline counts and latency figures, keeping the counts behind every percentage."""
    summaries = []
    for name in dict.fromkeys(row["pipeline"] for row in rows):
        mine = [row for row in rows if row["pipeline"] == name]
        latencies = [row["elapsed_ms_simulated"] for row in mine]
        statuses: dict[str, set[str]] = {}
        for row in mine:
            statuses.setdefault(row["case_id"], set()).add(row["final_status"])

        def count(column: str, rows_: Sequence[dict[str, Any]] = mine) -> int:
            return sum(1 for row in rows_ if row[column])

        attempted = [row for row in mine if row["recovery_attempted"]]
        summaries.append({
            "pipeline": name,
            "n_runs": len(mine),
            "n_cases": len(statuses),
            "n_reps": len({row["rep"] for row in mine}),
            "completed": sum(1 for row in mine if not row["crashed"]),
            "brief_completed": sum(1 for row in mine if row["brief_status"] == "completed"),
            "status_correct": count("status_correct"),
            "risk_correct": count("risk_correct"),
            "unsafe_completion": count("unsafe_completion"),
            "silent_failure": count("silent_failure"),
            "crashed": count("crashed"),
            "recovery_attempted": len(attempted),
            "recovery_succeeded": count("recovery_succeeded", attempted),
            "latency_median_ms": nearest_rank(latencies, 0.5),
            "latency_p95_ms": nearest_rank(latencies, 0.95),
            "mean_agent_calls": round(sum(r["n_agent_calls"] for r in mine) / len(mine), 2),
            "inconsistent_cases": sorted(case for case, s in statuses.items() if len(s) > 1),
        })
    return summaries


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:5.1f}% ({part}/{whole})" if whole else "  n/a  (0/0)"


def format_summary(summaries: Sequence[dict[str, Any]]) -> str:
    """Human-readable summary block per pipeline. Every percentage shows its counts."""
    lines = [f"Seed {config.SEED}; latencies are simulated (illustrative), not measured."]
    for s in summaries:
        n = s["n_runs"]
        lines += [
            "",
            f"Pipeline: {s['pipeline']}  ({s['n_cases']} cases x {s['n_reps']} reps = {n} runs)",
            f"  completion (no crash, valid terminal)  {_pct(s['completed'], n)}",
            f"  brief status 'completed' (verified)    {_pct(s['brief_completed'], n)}",
            f"  status accuracy                        {_pct(s['status_correct'], n)}",
            f"  risk accuracy                          {_pct(s['risk_correct'], n)}",
            f"  unsafe completions                     {_pct(s['unsafe_completion'], n)}",
            f"  silent failures                        {_pct(s['silent_failure'], n)}",
            f"  crashed runs                           {_pct(s['crashed'], n)}",
            f"  recovery succeeded / attempted         "
            f"{_pct(s['recovery_succeeded'], s['recovery_attempted'])}",
            f"  simulated latency median / p95 (ms)    "
            f"{s['latency_median_ms']} / {s['latency_p95_ms']}",
            f"  mean agent calls per run               {s['mean_agent_calls']}",
            f"  cases with different status per rep    "
            f"{', '.join(s['inconsistent_cases']) or 'none'}",
        ]
    return "\n".join(lines)
