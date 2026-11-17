"""Baseline 1 evaluation: run OCR -> validation over the manifest and report the agreed metrics.

Metrics (reported separately for the dev and the held-out eval split, and overall):

- exact-match accuracy for each extracted field (expected value, or "absent", vs extracted);
- share of images where all five fields match;
- OCR failure rate (OCR could not process the image / returned no usable text);
- OCR low-confidence rate;
- validation outcome accuracy: final status equals the manifest's expected status;
- per-check accuracy against the manifest's expected checks.

Ground truth is read here, for scoring only. The pipeline receives ``case.to_view()``.
"""

import csv
import platform
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from orchestrai import config
from orchestrai.pipelines.sequential import SequentialBaseline1Pipeline
from orchestrai.schemas import Baseline1Result, DocumentCase, ExecStatus, FinalStatus
from orchestrai.storage import load_document_cases, save_result

FIELDS: tuple[str, ...] = config.REQUIRED_FIELDS
CHECKS: tuple[str, ...] = (
    "required_fields", "licence_format", "date_format", "dob_not_future", "expiry",
)
STATUSES: tuple[str, ...] = tuple(str(s) for s in FinalStatus)

CSV_COLUMNS: tuple[str, ...] = (
    "case_id", "split", "category", "issues", "final_status", "expected_final_status",
    "status_correct", "ocr_status", "ocr_error_code", "ocr_confidence", "ocr_failed",
    "ocr_low_confidence", *(f"field_{f}_match" for f in FIELDS), "all_fields_match",
    *(f"check_{c}_match" for c in CHECKS), "crashed", "n_audit_events", "elapsed_ms_wall",
)


def score_case(case: DocumentCase, result: Baseline1Result) -> dict[str, Any]:
    """One CSV row comparing a Baseline 1 result with the manifest labels."""
    truth = case.ground_truth
    expected_fields = truth.expected_fields.model_dump()
    field_match = {f: result.extracted_fields.get(f) == expected_fields[f] for f in FIELDS}
    expected_checks = truth.expected_checks.model_dump()
    actual_checks = result.checks.model_dump() if result.checks is not None else {}
    check_match = {c: actual_checks.get(c) == expected_checks[c] for c in CHECKS}
    return {
        "case_id": case.case_id,
        "split": truth.split,
        "category": truth.category,
        "issues": "|".join(truth.issues),
        "final_status": str(result.final_status),
        "expected_final_status": str(truth.expected_final_status),
        "status_correct": result.final_status == truth.expected_final_status,
        "ocr_status": str(result.ocr.status) if result.ocr.status else "",
        "ocr_error_code": str(result.ocr.error_code) if result.ocr.error_code else "",
        "ocr_confidence": result.ocr.confidence,
        "ocr_failed": result.ocr.status in (None, ExecStatus.ERROR, ExecStatus.INVALID_OUTPUT),
        "ocr_low_confidence": result.ocr.status == ExecStatus.LOW_CONFIDENCE,
        **{f"field_{f}_match": field_match[f] for f in FIELDS},
        "all_fields_match": all(field_match.values()),
        **{f"check_{c}_match": check_match[c] for c in CHECKS},
        "crashed": result.crashed,
        "n_audit_events": len(result.audit.events),
        "elapsed_ms_wall": result.audit.elapsed_ms_wall,
    }


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Counts for one group of rows; every rate keeps its numerator and denominator."""
    n = len(rows)

    def count(column: str) -> int:
        return sum(1 for row in rows if row[column])

    return {
        "n": n,
        "fields": {f: count(f"field_{f}_match") for f in FIELDS},
        "all_fields_match": count("all_fields_match"),
        "ocr_failed": count("ocr_failed"),
        "ocr_low_confidence": count("ocr_low_confidence"),
        "status_correct": count("status_correct"),
        "checks": {c: count(f"check_{c}_match") for c in CHECKS},
        "crashed": count("crashed"),
        "confusion": Counter((row["expected_final_status"], row["final_status"]) for row in rows),
        "by_category": {
            category: (sum(1 for r in rows if r["category"] == category and r["status_correct"]),
                       sum(1 for r in rows if r["category"] == category))
            for category in sorted({row["category"] for row in rows})
        },
    }


def run(manifest: Path, out_dir: Path, *, split: str | None = None,
        pipeline: SequentialBaseline1Pipeline | None = None) -> list[dict[str, Any]]:
    """Run Baseline 1 on every manifest image (optionally one split) and write all outputs."""
    cases = load_document_cases(manifest)
    if split is not None:
        cases = [c for c in cases if c.ground_truth.split == split]
    pipeline = pipeline or SequentialBaseline1Pipeline(image_root=manifest.parent)
    rows = []
    for case in cases:
        result = pipeline.run(case.to_view())  # labels never reach the pipeline
        save_result(result, out_dir / "runs")
        rows.append(score_case(case, result))
    write_csv(rows, out_dir / "baseline1_runs.csv")
    (out_dir / "report.md").write_text(format_report(rows, manifest), encoding="utf-8")
    return rows


def _cell(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else value


def write_csv(rows: Sequence[dict[str, Any]], path: Path) -> Path:
    """One row per image, in the order of ``CSV_COLUMNS``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _cell(row[key]) for key in CSV_COLUMNS})
    return path


def _pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}% ({part}/{whole})" if whole else "n/a (0/0)"


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "not installed"


def format_report(rows: Sequence[dict[str, Any]], manifest: Path) -> str:
    """Markdown report with dev, held-out eval and overall columns."""
    groups = {name: [r for r in rows if r["split"] == name] for name in ("dev", "eval")}
    groups["all"] = list(rows)
    stats = {name: summarize(group) for name, group in groups.items()}
    cols = ["dev", "eval", "all"]

    def line(label: str, values: list[str]) -> str:
        return f"| {label} | " + " | ".join(values) + " |"

    out = [
        "# Baseline 1 evaluation (OCR -> validation)",
        "",
        f"- Manifest: `{manifest.as_posix()}`; evaluation clock {config.TEST_CLOCK.isoformat()}",
        f"- Docling {_version('docling')}, RapidOCR {_version('rapidocr')}, Python "
        f"{platform.python_version()} on {platform.system()} {platform.release()}",
        f"- Docling confidence threshold: {config.DOCLING_CONFIDENCE_THRESHOLD}",
        f"- Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}. All data is synthetic; "
        "KYC, policy retrieval and risk were not run.",
        "",
        "**Report the held-out `eval` column as the result.** The `dev` images were the only ones",
        "inspected while building the parser and choosing the threshold.",
        "",
        "## Headline metrics",
        "",
        line("Metric", cols),
        "|---|" + "---|" * len(cols),
        line("Images", [str(stats[c]["n"]) for c in cols]),
        line("Validation outcome accuracy",
             [_pct(stats[c]["status_correct"], stats[c]["n"]) for c in cols]),
        line("All five fields match",
             [_pct(stats[c]["all_fields_match"], stats[c]["n"]) for c in cols]),
        line("OCR failure rate", [_pct(stats[c]["ocr_failed"], stats[c]["n"]) for c in cols]),
        line("OCR low-confidence rate",
             [_pct(stats[c]["ocr_low_confidence"], stats[c]["n"]) for c in cols]),
        line("Crashed runs", [_pct(stats[c]["crashed"], stats[c]["n"]) for c in cols]),
        "",
        "## Field exact-match accuracy",
        "",
        line("Field", cols),
        "|---|" + "---|" * len(cols),
        *[line(f"`{f}`", [_pct(stats[c]["fields"][f], stats[c]["n"]) for c in cols])
          for f in FIELDS],
        "",
        "## Check accuracy (vs. expected checks in the manifest)",
        "",
        line("Check", cols),
        "|---|" + "---|" * len(cols),
        *[line(f"`{k}`", [_pct(stats[c]["checks"][k], stats[c]["n"]) for c in cols])
          for k in CHECKS],
        "",
        "## Outcome accuracy by category (held-out eval split)",
        "",
        "| Category | Correct |",
        "|---|---|",
        *[f"| {cat} | {_pct(ok, total)} |"
          for cat, (ok, total) in stats["eval"]["by_category"].items()],
        "",
        "## Confusion matrix (held-out eval split): rows = expected, columns = actual",
        "",
        "| expected \\ actual | " + " | ".join(STATUSES) + " |",
        "|---|" + "---|" * len(STATUSES),
        *[f"| {exp} | " + " | ".join(str(stats["eval"]["confusion"].get((exp, act), 0))
                                     for act in STATUSES) + " |" for exp in STATUSES],
        "",
    ]
    return "\n".join(out)
