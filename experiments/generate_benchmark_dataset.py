"""Generates the synthetic onboarding benchmark dataset.

    python experiments/generate_benchmark_dataset.py --seed 42 --size 1000 \
        --out data/synthetic/benchmark_v1

Writes ``cases.jsonl`` (runtime inputs), ``ground_truth.jsonl`` (labels, kept apart) and
``manifest.json`` (seed, counts, SHA-256). The same seed and size reproduce the files exactly.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from orchestrai import config
from orchestrai.dataset.files import read_manifest, write_dataset
from orchestrai.dataset.generator import generate_dataset


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, generate and write the dataset; return the exit code."""
    parser = argparse.ArgumentParser(description="Generate the synthetic benchmark dataset.")
    parser.add_argument("--seed", type=int, default=config.SEED)
    parser.add_argument("--size", type=int, default=1000)
    parser.add_argument("--out", type=Path, default=Path("data/synthetic/benchmark_v1"))
    args = parser.parse_args(argv)

    write_dataset(generate_dataset(seed=args.seed, size=args.size), args.out, seed=args.seed)
    manifest = read_manifest(args.out)
    print(f"{manifest['dataset_id']}: {manifest['size']} cases written to {args.out}")
    for name, count in manifest["categories"].items():
        print(f"  {name:<22} {count}")
    print("expected final status:", manifest["expected_final_status"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
