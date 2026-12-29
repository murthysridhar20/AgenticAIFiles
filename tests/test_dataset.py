"""Tests for the benchmark dataset: the labelling oracle, the generator and the file format."""

import ast
import json
from collections import Counter
from pathlib import Path

import pytest

from helpers import FIXTURES, load_case
from orchestrai import config
from orchestrai.dataset import oracle
from orchestrai.dataset.files import (
    CASES_FILE,
    LABELS_FILE,
    load_case_views,
    load_dataset,
    load_labels,
    read_manifest,
    write_dataset,
)
from orchestrai.dataset.generator import (
    CATEGORY_WEIGHTS,
    SURNAMES,
    VARIANTS,
    allocate,
    generate_dataset,
)
from orchestrai.schemas import CaseView, FinalStatus

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "data" / "synthetic" / "benchmark_v1"
FIXTURE_IDS = [f"CASE-{number:03d}" for number in range(1, 11)]
LABEL_FIELDS = ("checks", "risk_category", "expected_final_status", "expected_recovery_tiers",
                "expected_next_step")


@pytest.fixture(scope="module")
def records():
    return generate_dataset(seed=config.SEED, size=1000)


# ---------------------------------------------------------------------- oracle


@pytest.mark.parametrize("case_id", FIXTURE_IDS)
def test_oracle_reproduces_every_hand_written_label(case_id: str) -> None:
    case = load_case(case_id)
    derived = oracle.derive_ground_truth(
        case.to_view(), identity_consistent=case.ground_truth.identity_consistent)
    for name in LABEL_FIELDS:
        assert getattr(derived, name) == getattr(case.ground_truth, name), name


def test_oracle_is_independent_of_the_code_it_scores() -> None:
    tree = ast.parse(Path(oracle.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported & {"orchestrai.rules", "orchestrai.benchmark"} == set()
    assert not any(module.startswith(("orchestrai.agents", "orchestrai.pipelines"))
                   for module in imported if module)


def test_oracle_refuses_a_conflict_that_changes_the_label() -> None:
    data = json.loads((FIXTURES / "case_006.json").read_text(encoding="utf-8"))
    del data["ground_truth"]
    data["document"]["fallback_ocr"]["fields"]["name"] = "Someone Else"  # identity now differs
    with pytest.raises(oracle.AmbiguousLabelError):
        oracle.derive_ground_truth(CaseView.model_validate(data), identity_consistent=True)


def test_oracle_never_approves_without_positive_proof(records) -> None:
    for record in records:
        truth = record.case.ground_truth
        if truth.expected_final_status != FinalStatus.VERIFIED_IN_SIMULATION:
            continue
        checks = truth.checks
        assert {checks.required_fields, checks.format, checks.expiry,
                checks.identity_consistency} == {"pass"}
        assert checks.verification == "match" and checks.policy_evidence == "found"
        assert truth.risk_category in ("low", "medium")


# ------------------------------------------------------------------- generator


def test_allocate_keeps_the_total() -> None:
    assert allocate(1000, CATEGORY_WEIGHTS) == CATEGORY_WEIGHTS
    assert sum(allocate(37, CATEGORY_WEIGHTS).values()) == 37


def test_category_counts_match_the_specified_mix(records) -> None:
    assert Counter(record.category for record in records) == CATEGORY_WEIGHTS
    used = {(record.category, record.variant) for record in records}
    assert used == {(c, v.name) for c, variants in VARIANTS.items() for v in variants}


def test_generation_is_deterministic_and_seed_dependent(records) -> None:
    again = generate_dataset(seed=config.SEED, size=1000)
    assert [r.model_dump() for r in again] == [r.model_dump() for r in records]
    other = generate_dataset(seed=config.SEED + 1, size=1000)
    assert [r.case.model_dump() for r in other] != [r.case.model_dump() for r in records]


def test_generated_data_is_synthetic_and_unique(records) -> None:
    ids = [record.case.case_id for record in records]
    assert len(set(ids)) == len(ids)
    licence_owner: dict[str, str] = {}
    for record in records:
        case = record.case
        names = [case.applicant_declared.name]
        if case.registry_record is not None:
            names.append(case.registry_record.name)
        for reading in (case.document.primary_ocr, case.document.fallback_ocr):
            if reading is None:
                continue
            # A low-confidence reading is deliberately garbled ("Fictionol"), as in CASE-002.
            confident = reading.confidence >= config.OCR_CONFIDENCE_THRESHOLD
            if reading.fields.name is not None and confident:
                names.append(reading.fields.name)
            if reading.fields.licence_number is not None:
                assert reading.fields.licence_number.startswith("DL-SAMPLE-")
                owner = licence_owner.setdefault(reading.fields.licence_number, case.case_id)
                assert owner == case.case_id  # no number is shared between applicants
        assert all(name.split()[-1] in SURNAMES for name in names), names


def test_case_id_does_not_reveal_the_category(records) -> None:
    first_hundred = {record.category for record in records[:100]}
    assert len(first_hundred) >= 5  # shuffled, not written category by category


# ------------------------------------------------------------------ file format


def test_runtime_file_holds_no_labels(tmp_path: Path, records) -> None:
    write_dataset(records[:50], tmp_path, seed=config.SEED)
    for line in (tmp_path / CASES_FILE).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert "ground_truth" not in row and "category" not in row and "variant" not in row
    assert len(load_case_views(tmp_path)) == 50
    assert len(load_labels(tmp_path)) == 50
    assert [case.case_id for case in load_dataset(tmp_path)] == \
        [record.case.case_id for record in records[:50]]


def test_changed_file_is_rejected(tmp_path: Path, records) -> None:
    write_dataset(records[:10], tmp_path, seed=config.SEED)
    labels = tmp_path / LABELS_FILE
    labels.write_text(labels.read_text(encoding="utf-8").replace("failed", "verified", 1) + "\n",
                      encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        load_dataset(tmp_path)


def test_committed_dataset_is_what_the_generator_produces(tmp_path: Path, records) -> None:
    write_dataset(records, tmp_path, seed=config.SEED)
    assert read_manifest(tmp_path) == read_manifest(COMMITTED)
