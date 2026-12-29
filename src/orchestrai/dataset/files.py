"""On-disk format of a benchmark dataset, with runtime inputs and labels in separate files.

    <dataset>/cases.jsonl          one CaseView per line: what a pipeline is allowed to see
    <dataset>/ground_truth.jsonl   one label per line: case_id, category, variant, ground_truth
    <dataset>/manifest.json        seed, size, generator version, counts and SHA-256 of both files

A pipeline run needs only ``cases.jsonl``. The labels are joined back in by the scorer, and the
manifest hashes mean a run can state exactly which dataset it used.
"""

import hashlib
import json
from collections import Counter
from pathlib import Path

from orchestrai import config
from orchestrai.dataset.generator import GENERATOR_VERSION, DatasetRecord
from orchestrai.schemas import CaseInput, CaseView, GroundTruth, StrictModel

CASES_FILE: str = "cases.jsonl"
LABELS_FILE: str = "ground_truth.jsonl"
MANIFEST_FILE: str = "manifest.json"


class LabelRecord(StrictModel):
    """One line of ``ground_truth.jsonl``."""

    case_id: str
    category: str
    variant: str
    ground_truth: GroundTruth


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_lines(path: Path, lines: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for line in lines:
            handle.write(line + "\n")


def write_dataset(records: list[DatasetRecord], out_dir: Path, *, seed: int) -> Path:
    """Write the three dataset files to ``out_dir`` and return the manifest path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cases_path, labels_path = out_dir / CASES_FILE, out_dir / LABELS_FILE
    _write_lines(cases_path, [record.case.to_view().model_dump_json() for record in records])
    _write_lines(labels_path, [
        LabelRecord(case_id=record.case.case_id, category=record.category,
                    variant=record.variant,
                    ground_truth=record.case.ground_truth).model_dump_json()
        for record in records
    ])
    statuses = Counter(str(r.case.ground_truth.expected_final_status) for r in records)
    manifest = {
        "dataset_id": f"orchestrai-benchmark-v{GENERATOR_VERSION}-seed{seed}-n{len(records)}",
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "size": len(records),
        "test_clock": config.TEST_CLOCK.isoformat(),
        "synthetic": True,
        "categories": dict(Counter(record.category for record in records)),
        "variants": dict(sorted(Counter(f"{r.category}/{r.variant}" for r in records).items())),
        "expected_final_status": dict(sorted(statuses.items())),
        "sha256": {CASES_FILE: _sha256(cases_path), LABELS_FILE: _sha256(labels_path)},
    }
    manifest_path = out_dir / MANIFEST_FILE
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def read_manifest(dataset_dir: Path) -> dict:
    """The manifest, after checking that both data files still match their recorded hashes."""
    manifest = json.loads((dataset_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    for name, expected in manifest["sha256"].items():
        if _sha256(dataset_dir / name) != expected:
            raise ValueError(f"{name} does not match the SHA-256 recorded in {MANIFEST_FILE}")
    return manifest


def load_case_views(dataset_dir: Path) -> list[CaseView]:
    """Runtime inputs only (no labels are read)."""
    lines = (dataset_dir / CASES_FILE).read_text(encoding="utf-8").splitlines()
    return [CaseView.model_validate_json(line) for line in lines if line.strip()]


def load_labels(dataset_dir: Path) -> dict[str, LabelRecord]:
    """Labels by case id. For scoring only."""
    lines = (dataset_dir / LABELS_FILE).read_text(encoding="utf-8").splitlines()
    labels = [LabelRecord.model_validate_json(line) for line in lines if line.strip()]
    return {label.case_id: label for label in labels}


def load_dataset(dataset_dir: Path) -> list[CaseInput]:
    """Cases joined with their labels, after verifying the manifest hashes. For the scorer."""
    read_manifest(dataset_dir)
    labels = load_labels(dataset_dir)
    views = load_case_views(dataset_dir)
    if {view.case_id for view in views} != set(labels) or len(views) != len(labels):
        raise ValueError("cases and labels do not cover the same case ids")
    return [CaseInput.model_validate(view.model_dump()
                                     | {"ground_truth": labels[view.case_id].ground_truth})
            for view in views]
