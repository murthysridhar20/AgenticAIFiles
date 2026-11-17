"""Loading fixtures and manifests, saving run outputs (shared by the CLI and the benchmarks)."""

import hashlib
import json
from pathlib import Path

from orchestrai.audit import write_jsonl
from orchestrai.schemas import Baseline1Result, CaseInput, DocumentCase, FinalResult


def load_case(path: Path) -> CaseInput:
    """Load and validate one fixture file."""
    return CaseInput.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_cases(fixtures_dir: Path) -> list[CaseInput]:
    """Load every ``case_*.json`` in ``fixtures_dir``, sorted by file name."""
    return [load_case(path) for path in sorted(fixtures_dir.glob("case_*.json"))]


def load_document_cases(manifest: Path, *, verify_images: bool = True) -> list[DocumentCase]:
    """Load a Baseline 1 manifest (one DocumentCase per line).

    With ``verify_images`` every image must exist and match its recorded SHA-256, so a run
    can never silently use a changed or missing image.
    """
    cases = [DocumentCase.model_validate_json(line)
             for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = [case.case_id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate case ids in {manifest.name}")
    if verify_images:
        for case in cases:
            image = manifest.parent / case.image.path
            if not image.is_file():
                raise FileNotFoundError(f"{case.case_id}: image not found: {case.image.path}")
            if hashlib.sha256(image.read_bytes()).hexdigest() != case.image.sha256:
                raise ValueError(f"{case.case_id}: image does not match its recorded sha256")
    return cases


def save_result(result: FinalResult | Baseline1Result, out_dir: Path) -> tuple[Path, Path]:
    """Write ``<out_dir>/<pipeline>/<CASE>.json`` and ``<CASE>.audit.jsonl``; return both paths."""
    folder = out_dir / str(result.pipeline)
    folder.mkdir(parents=True, exist_ok=True)
    result_path = folder / f"{result.request_id}.json"
    with result_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(result.model_dump_json(indent=2) + "\n")
    audit_path = write_jsonl(result.audit.events, folder / f"{result.request_id}.audit.jsonl")
    return result_path, audit_path
