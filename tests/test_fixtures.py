"""Tests for the hand-written fixtures in tests/fixtures and the policy stubs in data/policies.

These tests check shape and data-safety rules only. They never compute ground-truth labels:
labels are derived by hand from the rules (see each fixture's ``notes``).
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from orchestrai import config
from orchestrai.schemas import CaseInput, Faults

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
POLICIES = ROOT / "data" / "policies"
FIXTURE_FILES = sorted(FIXTURES.glob("case_*.json"))

# Expected final status per case, from the scenario table in docs/architecture.md section 4.
EXPECTED_FINAL_STATUS = {
    "CASE-001": "verified_in_simulation",
    "CASE-002": "verified_in_simulation",
    "CASE-003": "verified_in_simulation",
    "CASE-004": "needs_human_review",
    "CASE-005": "verified_in_simulation",
    "CASE-006": "needs_human_review",
    "CASE-007": "pending_evidence",
    "CASE-008": "needs_human_review",
    "CASE-009": "needs_human_review",
    "CASE-010": "failed",
}

NEXT_STEP_FOR_STATUS = {
    "verified_in_simulation": "approve_in_simulation",
    "needs_human_review": "human_review",
    "pending_evidence": "request_evidence",
    "failed": "safe_stop",
}

# Surnames that are obviously fictional (plus the deliberate OCR misreads used in fixtures).
SYNTHETIC_SURNAMES = {
    "Example", "Sample", "Placeholder", "Specimen", "Mock", "Dummy", "Fictional", "Testcase",
    "Sampie", "Fictionel",
}


def load_raw(path: Path) -> dict[str, Any]:
    """Return the fixture as plain JSON (before validation)."""
    return json.loads(path.read_text(encoding="utf-8"))


def load_case(path: Path) -> CaseInput:
    """Return the fixture validated as a CaseInput."""
    return CaseInput.model_validate(load_raw(path))


def all_names(case: CaseInput) -> list[str]:
    """Every person name that appears anywhere in a case."""
    names = [case.applicant_declared.name]
    for reading in (case.document.primary_ocr, case.document.fallback_ocr):
        if reading is not None and reading.fields.name is not None:
            names.append(reading.fields.name)
    if case.registry_record is not None:
        names.append(case.registry_record.name)
    return names


def test_there_are_exactly_ten_fixtures() -> None:
    assert [p.name for p in FIXTURE_FILES] == [f"case_{i:03d}.json" for i in range(1, 11)]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_fixture_parses_as_case_input(path: Path) -> None:
    load_case(path)


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_file_name_matches_case_id(path: Path) -> None:
    case = load_case(path)
    assert path.stem == "case_" + case.case_id.removeprefix("CASE-")


def test_case_ids_are_unique() -> None:
    ids = [load_case(p).case_id for p in FIXTURE_FILES]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_licence_numbers_use_the_synthetic_format(path: Path) -> None:
    case = load_case(path)
    for reading in (case.document.primary_ocr, case.document.fallback_ocr):
        if reading is not None and reading.fields.licence_number is not None:
            assert re.fullmatch(config.LICENCE_REGEX, reading.fields.licence_number)


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_names_are_obviously_fictional(path: Path) -> None:
    for name in all_names(load_case(path)):
        assert name.split()[-1] in SYNTHETIC_SURNAMES, name


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_fixture_spells_out_every_field(path: Path) -> None:
    """Fixtures must not rely on defaults: every top-level key and every fault flag is written."""
    raw = load_raw(path)
    assert set(raw) == set(CaseInput.model_fields)
    assert set(raw["faults"]) == set(Faults.model_fields)


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_expected_final_status_matches_scenario_table(path: Path) -> None:
    case = load_case(path)
    assert case.ground_truth.expected_final_status == EXPECTED_FINAL_STATUS[case.case_id]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_next_step_follows_final_status(path: Path) -> None:
    gt = load_case(path).ground_truth
    assert gt.expected_next_step == NEXT_STEP_FOR_STATUS[gt.expected_final_status]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_every_label_is_explained(path: Path) -> None:
    notes = load_case(path).ground_truth.notes
    assert len(notes) > 100, "notes must explain how each label was derived"


# ------------------------------------------------------------------- policies

POLICY_FILES = sorted(POLICIES.glob("*.md"))


def test_the_four_policies_exist() -> None:
    assert [p.stem for p in POLICY_FILES] == [
        "POLICY-DL-01", "POLICY-KYC-02", "POLICY-REVIEW-04", "POLICY-RISK-03",
    ]


@pytest.mark.parametrize("path", POLICY_FILES, ids=lambda p: p.stem)
def test_policy_first_line_is_its_id(path: Path) -> None:
    first_line = path.read_text(encoding="utf-8").splitlines()[0]
    assert first_line == path.stem
    assert re.fullmatch(r"POLICY-[A-Z]+-\d{2}", first_line)


@pytest.mark.parametrize("path", POLICY_FILES, ids=lambda p: p.stem)
def test_policy_is_marked_synthetic(path: Path) -> None:
    assert "Synthetic" in path.read_text(encoding="utf-8")
