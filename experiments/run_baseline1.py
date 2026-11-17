"""Run Baseline 1 (Docling OCR -> validation) over the synthetic dataset and write the report.

    python experiments/run_baseline1.py --manifest data/synthetic/baseline1/manifest.jsonl \
        --out results/baseline1

Writes ``<out>/report.md`` (dev / held-out eval / overall metrics), ``<out>/baseline1_runs.csv``
(one row per image) and ``<out>/runs/sequential/<CASE>.json`` + ``.audit.jsonl`` per image.
Needs the OCR extra: ``pip install -e ".[ocr]"``.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from orchestrai.baseline1_eval import run


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, run the evaluation, print the report."""
    parser = argparse.ArgumentParser(description="Evaluate Baseline 1 on the synthetic images.")
    parser.add_argument("--manifest", type=Path,
                        default=Path("data/synthetic/baseline1/manifest.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("results/baseline1"))
    parser.add_argument("--split", choices=["dev", "eval"], default=None,
                        help="run only one split (default: all 100 images)")
    args = parser.parse_args(argv)
    rows = run(args.manifest, args.out, split=args.split)
    sys.stdout.reconfigure(encoding="utf-8")  # the report contains arrows and dashes
    print((args.out / "report.md").read_text(encoding="utf-8"))
    print(f"wrote {len(rows)} rows to {args.out / 'baseline1_runs.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
