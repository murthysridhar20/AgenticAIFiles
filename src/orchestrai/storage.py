"""Loading fixtures and saving run outputs (shared by the CLI and the benchmark)."""

import json
from pathlib import Path

from orchestrai.audit import write_jsonl
from orchestrai.schemas import CaseInput, FinalResult


def load_case(path: Path) -> CaseInput:
    """Load and validate one fixture file."""
    return CaseInput.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_cases(fixtures_dir: Path) -> list[CaseInput]:
    """Load every ``case_*.json`` in ``fixtures_dir``, sorted by file name."""
    return [load_case(path) for path in sorted(fixtures_dir.glob("case_*.json"))]


def save_result(result: FinalResult, out_dir: Path) -> tuple[Path, Path]:
    """Write ``<out_dir>/<pipeline>/<CASE>.json`` and ``<CASE>.audit.jsonl``; return both paths."""
    folder = out_dir / str(result.pipeline)
    folder.mkdir(parents=True, exist_ok=True)
    result_path = folder / f"{result.request_id}.json"
    with result_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(result.model_dump_json(indent=2) + "\n")
    audit_path = write_jsonl(result.audit.events, folder / f"{result.request_id}.audit.jsonl")
    return result_path, audit_path
