"""Runs pipelines over fixtures for N repetitions and writes results CSV.

    python experiments/run_benchmark.py --pipelines sequential \
        --fixtures tests/fixtures --reps 5 --out results/

    python experiments/run_benchmark.py --pipelines sequential rule_based orchestrai \
        --dataset data/synthetic/benchmark_v1 --reps 1 --out results/benchmark_v1 --no-save-runs

``--dataset`` reads a generated dataset (cases and labels in separate files, hashes verified)
instead of the hand-written fixtures.

Writes ``<out>/raw_runs.csv`` (one row per pipeline x case x repetition) and the per-run outputs
under ``<out>/runs/benchmark/rep_<k>/``, then prints a summary per pipeline. Metric definitions:
docs/decisions.md D-65..D-75.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from orchestrai.benchmark import format_summary, run_benchmark, summarize_rows
from orchestrai.dataset.files import load_dataset
from orchestrai.pipelines import PIPELINES
from orchestrai.storage import load_cases


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the benchmark, print the summary; return the exit code."""
    parser = argparse.ArgumentParser(description="Benchmark the prototype pipelines (simulated).")
    parser.add_argument("--pipelines", nargs="+", default=["sequential"], choices=sorted(PIPELINES))
    parser.add_argument("--fixtures", type=Path, default=Path("tests/fixtures"))
    parser.add_argument("--dataset", type=Path, default=None,
                        help="generated dataset folder; replaces --fixtures")
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--out", type=Path, default=Path("results"))
    parser.add_argument("--no-save-runs", action="store_true",
                        help="skip writing per-run JSON/JSONL files")
    args = parser.parse_args(argv)

    source = args.dataset or args.fixtures
    cases = load_dataset(args.dataset) if args.dataset else load_cases(args.fixtures)
    if not cases:
        print(f"no cases found in {source}", file=sys.stderr)
        return 2
    rows = run_benchmark(args.pipelines, cases, args.reps, args.out,
                         save_runs=not args.no_save_runs)
    print(format_summary(summarize_rows(rows)))
    print(f"\nwrote {len(rows)} rows to {args.out / 'raw_runs.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
