"""Command-line entry point for running pipelines on fixtures.

    python -m orchestrai.cli run --pipeline sequential --case tests/fixtures/case_001.json
    python -m orchestrai.cli run-all --pipeline sequential

``run`` prints the FinalResult JSON. Both commands write ``<out>/<pipeline>/<CASE>.json`` and
``<out>/<pipeline>/<CASE>.audit.jsonl``. The fixture's ground truth is used only to print the
expected status next to the result; the pipeline itself only ever sees the CaseView.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from orchestrai.pipelines import PIPELINES, get_pipeline
from orchestrai.schemas import CaseInput, FinalResult
from orchestrai.storage import load_case, save_result

DEFAULT_FIXTURES = Path("tests/fixtures")
DEFAULT_OUT = Path("results/runs")


def _run_one(pipeline_name: str, case_path: Path, out_dir: Path, run_idx: int
             ) -> tuple[CaseInput, FinalResult]:
    case = load_case(case_path)
    result = get_pipeline(pipeline_name).run(case.to_view(), run_idx=run_idx)
    save_result(result, out_dir)
    return case, result


def cmd_run(args: argparse.Namespace) -> int:
    """Run one fixture and print its FinalResult as JSON."""
    _, result = _run_one(args.pipeline, args.case, args.out, args.run_idx)
    # ASCII-escaped so any console encoding can print it; the saved file is UTF-8.
    print(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=True))
    return 1 if result.crashed else 0


def cmd_run_all(args: argparse.Namespace) -> int:
    """Run every ``case_*.json`` fixture and print one summary line per case."""
    paths = sorted(args.fixtures.glob("case_*.json"))
    if not paths:
        print(f"no fixtures found in {args.fixtures}", file=sys.stderr)
        return 2
    crashed = 0
    print(f"{'case':<10} {'final_status':<24} {'expected':<24} first reason")
    for path in paths:
        case, result = _run_one(args.pipeline, path, args.out, args.run_idx)
        crashed += result.crashed
        expected = str(case.ground_truth.expected_final_status)
        mark = "" if expected == result.final_status else "  <- differs from ground truth"
        reason = result.status_reasons[0] if result.status_reasons else "-"
        print(f"{result.request_id:<10} {result.final_status!s:<24} {expected:<24} {reason}{mark}")
    print(f"\nwrote {2 * len(paths)} files to {args.out / args.pipeline}"
          + (f"; {crashed} crashed run(s)" if crashed else ""))
    return 1 if crashed else 0


def build_parser() -> argparse.ArgumentParser:
    """The argument parser for both subcommands."""
    parser = argparse.ArgumentParser(prog="python -m orchestrai.cli",
                                     description="Run OrchestrAI prototype pipelines (simulated).")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--pipeline", required=True, choices=sorted(PIPELINES))
        p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output folder")
        p.add_argument("--run-idx", type=int, default=0, help="repetition index (seeds latency)")

    run = sub.add_parser("run", help="run one fixture and print its FinalResult")
    common(run)
    run.add_argument("--case", type=Path, required=True, help="path to a case_NNN.json fixture")
    run.set_defaults(func=cmd_run)

    run_all = sub.add_parser("run-all", help="run every fixture in a folder")
    common(run_all)
    run_all.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    run_all.set_defaults(func=cmd_run_all)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and run the chosen command; return the exit code."""
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
