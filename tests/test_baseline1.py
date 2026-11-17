"""Tests for Baseline 1: synthetic dataset, Docling OCR agent, document validation, decision,
OCR -> validation pipeline and evaluation.

A fake OCR engine stands in for Docling here, so these tests run without the ``ocr`` extra.
``test_docling_end_to_end`` runs the real engine on two images when ORCHESTRAI_RUN_DOCLING=1.
"""

import hashlib
import itertools
import os
from collections import Counter
from pathlib import Path

import pytest

from orchestrai import config, rules
from orchestrai.agents import build_baseline1_registry
from orchestrai.agents.ocr import DoclingOcrAgent, parse_fields
from orchestrai.agents.validation import DocumentValidationAgent
from orchestrai.baseline1_eval import CSV_COLUMNS, format_report, run, score_case
from orchestrai.pipelines.sequential import NOT_IN_BASELINE1, SequentialBaseline1Pipeline
from orchestrai.schemas import (
    Capability,
    CheckResult,
    DocumentCase,
    DocumentCaseView,
    DocumentChecks,
    ErrorCode,
    ExecStatus,
    FinalStatus,
    OcrFields,
    Task,
)
from orchestrai.storage import load_document_cases

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "synthetic" / "baseline1" / "manifest.jsonl"
NOW = config.TEST_CLOCK
LABELS = {"licence_number": "Licence No", "name": "Name", "dob": "Date of Birth",
          "valid_till": "Valid Till", "address": "Address"}


@pytest.fixture(scope="module")
def cases() -> list[DocumentCase]:
    return load_document_cases(MANIFEST)


def text_from_fields(fields: dict) -> str:
    """OCR-like text for a fake engine: a header plus one 'Label: value' line per present field."""
    lines = ["SYNTHETIC / TEST ONLY", "Specimen driving licence. Not a real document."]
    lines += [f"{LABELS[k]}: {v}" for k, v in fields.items() if v is not None]
    return "\n".join(lines)


class FakeEngine:
    """Stands in for Docling: returns prepared text per image file name."""

    def __init__(self, texts: dict[str, str], confidence: float | None = 0.95) -> None:
        self.texts = texts
        self.confidence = confidence
        self.seen: list[str] = []

    def __call__(self, path: Path) -> tuple[str, float | None]:
        self.seen.append(path.name)
        return self.texts[path.name], self.confidence


def pipeline_with(engine) -> SequentialBaseline1Pipeline:
    registry = build_baseline1_registry(ocr_agent=DoclingOcrAgent(converter=engine))
    return SequentialBaseline1Pipeline(image_root=MANIFEST.parent, registry=registry)


def faithful_engine(cases: list[DocumentCase]) -> FakeEngine:
    """An engine that 'reads' each image perfectly (built from the manifest, test-only)."""
    return FakeEngine({Path(c.image.path).name: text_from_fields(
        c.ground_truth.expected_fields.model_dump()) for c in cases})


# ------------------------------------------------------------------ dataset


def test_manifest_has_the_agreed_mix(cases) -> None:
    assert len(cases) == 100
    counts = Counter(c.ground_truth.category for c in cases)
    assert counts == {"valid": 50, "missing_fields": 15, "malformed": 10, "expired": 10,
                      "ocr_challenge": 10, "multiple_issues": 5}


def test_splits_are_20_dev_80_eval_and_stratified(cases) -> None:
    splits = Counter(c.ground_truth.split for c in cases)
    assert splits == {"dev": 20, "eval": 80}
    dev = Counter(c.ground_truth.category for c in cases if c.ground_truth.split == "dev")
    assert dev == {"valid": 10, "missing_fields": 3, "malformed": 2, "expired": 2,
                   "ocr_challenge": 2, "multiple_issues": 1}


def test_every_image_exists_and_matches_its_hash(cases) -> None:
    for case in cases:
        data = (MANIFEST.parent / case.image.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == case.image.sha256
        assert data[:8] == b"\x89PNG\r\n\x1a\n"


def test_data_is_clearly_synthetic(cases) -> None:
    surnames = {"Example", "Sample", "Placeholder", "Specimen", "Mock", "Dummy", "Fictional",
                "Testcase"}
    for case in cases:
        fields = case.ground_truth.expected_fields
        if fields.name:
            assert fields.name.split()[-1] in surnames
        if fields.licence_number:
            assert "SAMPLE" in fields.licence_number


def test_view_carries_no_labels(cases) -> None:
    view = cases[0].to_view()
    assert isinstance(view, DocumentCaseView)
    assert "ground_truth" not in view.model_dump()
    assert not isinstance(cases[0], DocumentCaseView)


def test_case_ids_do_not_reveal_categories(cases) -> None:
    first_ten = {c.ground_truth.category for c in cases[:10]}
    assert len(first_ten) > 1


# -------------------------------------------------------------- validation


GOOD = {"licence_number": "DL-SAMPLE-MH-000123", "name": "Asha Example", "dob": "1994-06-12",
        "valid_till": "2030-06-11", "address": "10 Sample Road, Example City"}


def doc_checks(**changes) -> dict:
    fields = OcrFields.model_validate(GOOD | changes)
    return rules.validate_document(fields, NOW).checks.model_dump()


def test_all_good_passes_every_check() -> None:
    assert set(doc_checks().values()) == {"pass"}


@pytest.mark.parametrize(("changes", "check", "expected"), [
    ({"licence_number": "DL-SAMPLE-MH-12345"}, "licence_format", "fail"),
    ({"licence_number": None}, "licence_format", "unknown"),
    ({"dob": "12/06/1994"}, "date_format", "fail"),
    ({"valid_till": "2030-06-31"}, "date_format", "fail"),
    ({"dob": None}, "date_format", "unknown"),
    ({"dob": "2027-01-01"}, "dob_not_future", "fail"),
    ({"dob": "2026-01-01"}, "dob_not_future", "pass"),  # born on the evaluation date
    ({"dob": "12/06/1994"}, "dob_not_future", "unknown"),
    ({"valid_till": "2025-12-31"}, "expiry", "fail"),
    ({"valid_till": "11-06-2030"}, "expiry", "unknown"),
    ({"address": "   "}, "required_fields", "fail"),
])
def test_document_checks(changes, check, expected) -> None:
    assert doc_checks(**changes)[check] == expected


def test_rules_reproduce_every_manifest_label(cases) -> None:
    """The labels were set by construction; the shared rules must agree with all 100."""
    for case in cases:
        out = rules.validate_document(case.ground_truth.expected_fields, NOW)
        assert out.checks == case.ground_truth.expected_checks, case.case_id


# ---------------------------------------------------------------- decision


def b1_facts(**changes) -> rules.Baseline1Facts:
    base = rules.Baseline1Facts(
        ocr_status=ExecStatus.SUCCESS, validation_completed=True,
        checks=DocumentChecks(**{k: "pass" for k in DocumentChecks.model_fields}))
    return rules.Baseline1Facts.model_validate(base.model_dump() | changes)


@pytest.mark.parametrize(("changes", "status"), [
    ({}, FinalStatus.VERIFIED_IN_SIMULATION),
    ({"ocr_status": None}, FinalStatus.FAILED),
    ({"ocr_status": ExecStatus.ERROR, "ocr_error_code": "NO_TEXT"}, FinalStatus.FAILED),
    ({"validation_completed": False}, FinalStatus.FAILED),
    ({"missing_fields": ["address"]}, FinalStatus.PENDING_EVIDENCE),
    ({"ocr_status": ExecStatus.LOW_CONFIDENCE}, FinalStatus.NEEDS_HUMAN_REVIEW),
])
def test_baseline1_decision(changes, status) -> None:
    assert rules.decide_baseline1_status(b1_facts(**changes)).final_status == status


def test_baseline1_default_facts_never_pass() -> None:
    decision = rules.decide_baseline1_status(rules.Baseline1Facts())
    assert decision.final_status == FinalStatus.FAILED
    assert decision.reasons == ["ocr_not_usable:NOT_RUN"]


def test_baseline1_no_default_to_pass_path_exhaustive() -> None:
    values = list(CheckResult)
    verified = 0
    for checks in itertools.product(values, repeat=5):
        for ocr in (*ExecStatus, None):
            for missing in (False, True):
                for completed in (True, False):
                    facts = rules.Baseline1Facts(
                        ocr_status=ocr, validation_completed=completed,
                        missing_fields=["address"] if missing else [],
                        checks=DocumentChecks(**dict(zip(DocumentChecks.model_fields, checks,
                                                         strict=True))))
                    decision = rules.decide_baseline1_status(facts)
                    ok = (ocr == ExecStatus.SUCCESS and completed and not missing
                          and all(c == CheckResult.PASS for c in checks))
                    assert (decision.final_status == FinalStatus.VERIFIED_IN_SIMULATION) == ok
                    assert decision.automatic_approval_blocked == (not ok)
                    verified += ok
    assert verified == 1


# ---------------------------------------------------------------- OCR agent


def test_parser_reads_three_layouts() -> None:
    colon = "Licence No: DL-SAMPLE-MH-000123\nName: Asha Example\nDate of Birth: 1994-06-12"
    dash = "DL NUMBER - DL-SAMPLE-MH-000123\nFULL NAME - Asha Example\nVALID UNTIL - 2030-06-11"
    stacked = "Licence Number\nDL-SAMPLE-MH-000123\nName\nAsha Example\nAddress\n10 Sample Road"
    assert parse_fields(colon).licence_number == "DL-SAMPLE-MH-000123"
    assert parse_fields(dash).valid_till == "2030-06-11"
    assert parse_fields(stacked).model_dump() == {
        "licence_number": "DL-SAMPLE-MH-000123", "name": "Asha Example", "dob": None,
        "valid_till": None, "address": "10 Sample Road"}


def test_parser_handles_pairs_merged_onto_one_line() -> None:
    """Real Docling output for dev image B1-043: all pairs on one line, and DOB read as D0B."""
    text = ("SYNTHETIC / TEST ONLY\nSpecimen driving licence. Not a real document.\n"
            "DL NUMBER - DL-SAMPLE-KA-882301 FULL NAME - Imran Mock D0B - 1977-12-30 "
            "VALID UNTIL - 2036-10-11 ADDRESS - 181 Test Avenue, Testville")
    assert parse_fields(text).model_dump() == {
        "licence_number": "DL-SAMPLE-KA-882301", "name": "Imran Mock", "dob": "1977-12-30",
        "valid_till": "2036-10-11", "address": "181 Test Avenue, Testville"}


def test_parser_accepts_a_dash_glued_to_the_label() -> None:
    """Real Docling output for dev image B1-053: the space before the dash was dropped."""
    fields = parse_fields("FULL NAME - Meera Dummy DOB- 2003-03-24 VALID UNTIL - 2024-02-11")
    assert (fields.name, fields.dob, fields.valid_till) == ("Meera Dummy", "2003-03-24",
                                                            "2024-02-11")


def test_parser_does_not_take_label_words_inside_values() -> None:
    fields = parse_fields("Licence No: DL-SAMPLE-MH-000123\nAddress: 4 Nameless Road, Example City")
    assert fields.licence_number == "DL-SAMPLE-MH-000123"
    assert fields.name is None
    assert fields.address == "4 Nameless Road, Example City"


def test_parser_keeps_malformed_values_and_blank_labels_as_missing() -> None:
    fields = parse_fields("Date of Birth: 12/06/1994\nAddress:\nValid Till: 2030-06-11")
    assert fields.dob == "12/06/1994"  # kept as read, so the format check can fail it
    assert fields.address is None
    assert fields.valid_till == "2030-06-11"


def test_parser_ignores_the_synthetic_banner() -> None:
    assert not any(parse_fields("SYNTHETIC / TEST ONLY\nSpecimen driving licence.").model_dump()
                   .values())


def ocr_run(engine, tmp_path: Path, name: str = "x.png"):
    image = tmp_path / name
    image.write_bytes(b"\x89PNG fake")
    task = Task(task_id="extract", capability="ocr", inputs={"image_path": str(image)})
    return DoclingOcrAgent(converter=engine).run(task, {})


def test_ocr_success_and_low_confidence(tmp_path: Path) -> None:
    good = ocr_run(FakeEngine({"x.png": text_from_fields(GOOD)}, 0.97), tmp_path)
    assert good.status == ExecStatus.SUCCESS
    assert good.output["ocr_fields"]["name"] == "Asha Example"
    assert good.output["ocr_engine"] == "docling"
    low = ocr_run(FakeEngine({"x.png": text_from_fields(GOOD)}, 0.30), tmp_path)
    assert (low.status, low.error_code) == (ExecStatus.LOW_CONFIDENCE, ErrorCode.LOW_CONFIDENCE)
    assert low.output["ocr_fields"]["name"] == "Asha Example"  # caller decides what to do
    none = ocr_run(FakeEngine({"x.png": text_from_fields(GOOD)}, None), tmp_path)
    assert none.status == ExecStatus.LOW_CONFIDENCE
    assert none.detail == "OCR engine gave no confidence score"


def test_ocr_errors_are_reported_not_swallowed(tmp_path: Path) -> None:
    def broken(path: Path):
        raise RuntimeError("model file missing")

    raised = ocr_run(broken, tmp_path)
    assert (raised.status, raised.error_code) == (ExecStatus.ERROR, ErrorCode.OCR_ERROR)
    assert "RuntimeError" in (raised.detail or "")
    empty = ocr_run(FakeEngine({"x.png": "   "}), tmp_path)
    assert empty.error_code == ErrorCode.NO_TEXT
    unlabelled = ocr_run(FakeEngine({"x.png": "lorem ipsum"}), tmp_path)
    assert unlabelled.error_code == ErrorCode.NO_TEXT
    missing = DoclingOcrAgent(converter=broken).run(
        Task(task_id="e", capability="ocr", inputs={"image_path": str(tmp_path / "nope.png")}), {})
    assert missing.error_code == ErrorCode.OCR_ERROR


def test_document_validation_needs_ocr_fields() -> None:
    result = DocumentValidationAgent().run(Task(task_id="v", capability="validation"), {})
    assert (result.status, result.error_code) == (ExecStatus.ERROR, ErrorCode.INTERNAL)


# ---------------------------------------------------------------- pipeline


def test_pipeline_with_a_perfect_reader_matches_every_label(cases) -> None:
    pipeline = pipeline_with(faithful_engine(cases))
    for case in cases:
        result = pipeline.run(case.to_view())
        assert result.final_status == case.ground_truth.expected_final_status, case.case_id
        assert result.checks == case.ground_truth.expected_checks
        assert score_case(case, result)["all_fields_match"]


def test_pipeline_runs_only_ocr_and_validation(cases) -> None:
    result = pipeline_with(faithful_engine(cases)).run(cases[0].to_view())
    assert result.tasks_completed == [Capability.OCR, Capability.VALIDATION]
    assert result.tasks_not_in_scope == list(NOT_IN_BASELINE1)
    assert result.scope == "ocr_validation"
    assert "KYC, policy retrieval and risk were not run" in result.final_summary
    events = [(e.component, e.event) for e in result.audit.events]
    assert events == [("extract", "step_started"), ("extract", "step_completed"),
                      ("validate", "step_started"), ("validate", "step_completed"),
                      ("pipeline", "final_decision")]


def test_ocr_failure_stops_the_run_as_failed(cases) -> None:
    def broken(path: Path):
        raise OSError("cannot decode image")

    result = pipeline_with(broken).run(cases[0].to_view())
    assert result.final_status == FinalStatus.FAILED
    assert result.status_reasons == ["ocr_not_usable:OCR_ERROR"]
    assert result.checks is None
    assert result.tasks_completed == []
    assert [e.event for e in result.audit.events][-2:] == ["step_failed", "final_decision"]


def test_low_confidence_still_validates_then_goes_to_review(cases) -> None:
    valid = next(c for c in cases if c.ground_truth.category == "valid")
    engine = faithful_engine(cases)
    engine.confidence = 0.2
    result = pipeline_with(engine).run(valid.to_view())
    assert result.final_status == FinalStatus.NEEDS_HUMAN_REVIEW
    assert result.status_reasons == ["ocr:low_confidence"]
    assert result.tasks_completed == [Capability.OCR, Capability.VALIDATION]


def test_pipeline_refuses_labelled_case(cases) -> None:
    with pytest.raises(TypeError, match="DocumentCaseView"):
        pipeline_with(faithful_engine(cases)).run(cases[0])  # type: ignore[arg-type]


def test_pipeline_never_sees_labels(cases) -> None:
    engine = faithful_engine(cases)
    pipeline_with(engine).run(cases[0].to_view())
    assert engine.seen == [Path(cases[0].image.path).name]  # only the image path reached OCR


# -------------------------------------------------------------- evaluation


def test_evaluation_writes_report_csv_and_audits(cases, tmp_path: Path) -> None:
    rows = run(MANIFEST, tmp_path, split="dev", pipeline=pipeline_with(faithful_engine(cases)))
    assert len(rows) == 20
    assert all(row["split"] == "dev" for row in rows)
    assert tuple(rows[0]) == CSV_COLUMNS
    assert (tmp_path / "baseline1_runs.csv").read_text(encoding="utf-8").count("\n") == 21
    assert len(list((tmp_path / "runs" / "sequential").glob("*.audit.jsonl"))) == 20
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "| Validation outcome accuracy | 100.0% (20/20) | n/a (0/0) | 100.0% (20/20) |" in report


def test_report_counts_field_misses(cases) -> None:
    case = next(c for c in cases if c.ground_truth.category == "valid")
    fields = case.ground_truth.expected_fields.model_dump() | {"name": "Wrong Name"}
    engine = FakeEngine({Path(case.image.path).name: text_from_fields(fields)})
    row = score_case(case, pipeline_with(engine).run(case.to_view()))
    assert row["field_name_match"] is False
    assert row["all_fields_match"] is False
    assert row["status_correct"] is True  # a misread name still passes Baseline 1 validation
    assert "Validation outcome accuracy" in format_report([row], MANIFEST)


@pytest.mark.skipif(os.environ.get("ORCHESTRAI_RUN_DOCLING") != "1",
                    reason="slow: set ORCHESTRAI_RUN_DOCLING=1 to run real Docling OCR")
def test_docling_end_to_end(cases) -> None:  # pragma: no cover - needs the ocr extra
    pipeline = SequentialBaseline1Pipeline(image_root=MANIFEST.parent)
    for case in [c for c in cases if c.ground_truth.split == "dev"][:2]:
        result = pipeline.run(case.to_view())
        assert result.ocr.agent_id == "ocr_docling"
        assert not result.crashed
