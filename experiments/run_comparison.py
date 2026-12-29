"""Architecture comparison: three pipelines on independently seeded datasets, with statistics.

    python experiments/run_comparison.py --replications 30 --size 1000 --out results/comparison_v1

Every replication generates a fresh dataset (seed = first seed + k) and runs the same requests
through all three pipelines. Outputs, all derived from ``per_request.csv.gz``:

    per_request.csv.gz     one row per pipeline x request (the raw record)
    per_replication.csv    metrics per pipeline and dataset
    summary.csv            mean, SD and 95% CI across datasets
    pooled.csv             request-level counts with Wilson 95% intervals
    per_category.csv       the summary broken down by scenario category
    per_variant.csv        status accuracy per scenario variant
    paired.csv             OrchestrAI minus each baseline: paired t, Wilcoxon, d_z, McNemar
    run_metadata.json      experiment id, seeds, dataset hashes, software versions

Latency is simulated (seeded, no real service is called); only ``orchestration_wall_ms`` is
measured, and it covers the orchestration code alone.
"""

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from orchestrai import config
from orchestrai.dataset.generator import GENERATOR_VERSION, generate_dataset
from orchestrai.evaluation import (
    paired_comparison,
    per_replication,
    pooled_proportions,
    run_comparison,
    summarise_replications,
)

PIPELINES: tuple[str, ...] = ("sequential", "rule_based", "orchestrai")
PACKAGES: tuple[str, ...] = ("orchestrai", "langgraph", "pydantic", "pandas", "numpy", "scipy")


def _git_commit() -> str:
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True, cwd=Path(__file__).resolve().parent)
        dirty = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True,
                               check=True, cwd=Path(__file__).resolve().parent)
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return done.stdout.strip() + (" (with uncommitted changes)" if dirty.stdout.strip() else "")


def _dataset_hash(seed: int, size: int) -> str:
    """SHA-256 of the runtime inputs of one replication's dataset."""
    lines = "\n".join(record.case.to_view().model_dump_json()
                      for record in generate_dataset(seed=seed, size=size))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the comparison and write every output file; return the exit code."""
    parser = argparse.ArgumentParser(description="Compare the three pipelines (simulated).")
    parser.add_argument("--replications", type=int, default=30)
    parser.add_argument("--first-seed", type=int, default=config.SEED)
    parser.add_argument("--size", type=int, default=1000)
    parser.add_argument("--out", type=Path, default=Path("results/comparison_v1"))
    args = parser.parse_args(argv)
    if args.replications < 2:
        print("at least 2 replications are needed for an interval", file=sys.stderr)
        return 2

    seeds = list(range(args.first_seed, args.first_seed + args.replications))
    started = datetime.now(UTC)
    rows = run_comparison(PIPELINES, seeds, args.size)
    replications = per_replication(rows)

    args.out.mkdir(parents=True, exist_ok=True)
    rows.to_csv(args.out / "per_request.csv.gz", index=False, compression="gzip")
    replications.to_csv(args.out / "per_replication.csv", index=False)
    summary = summarise_replications(replications)
    summary.to_csv(args.out / "summary.csv", index=False)
    pooled_proportions(rows).to_csv(args.out / "pooled.csv", index=False)
    summarise_replications(per_replication(rows, by=["category"]), by=["category"]).to_csv(
        args.out / "per_category.csv", index=False)
    (rows.groupby(["category", "variant", "pipeline"], sort=True)
         .agg(n=("status_correct", "size"), correct=("status_correct", "sum"),
              unsafe=("unsafe_completion", "sum"))
         .reset_index().to_csv(args.out / "per_variant.csv", index=False))
    paired = [line for baseline in PIPELINES[:-1]
              for line in paired_comparison(rows, replications, PIPELINES[-1], baseline)]
    pd.DataFrame(paired).to_csv(args.out / "paired.csv", index=False)

    metadata = {
        "experiment_id": f"comparison-{started.strftime('%Y%m%dT%H%M%SZ')}",
        "started_utc": started.isoformat(),
        "finished_utc": datetime.now(UTC).isoformat(),
        "pipelines": list(PIPELINES),
        "replications": args.replications,
        "requests_per_replication": args.size,
        "seeds": seeds,
        "generator_version": GENERATOR_VERSION,
        "dataset_sha256_by_seed": {str(seed): _dataset_hash(seed, args.size) for seed in seeds},
        "simulated_clock": config.TEST_CLOCK.isoformat(),
        "latency": "simulated from a seeded RNG; no real service or LLM is called",
        "llm": "none",
        "config": {name: getattr(config, name) for name in (
            "OCR_CONFIDENCE_THRESHOLD", "MAX_ATTEMPTS_PER_TASK", "MAX_RECOVERY_STEPS",
            "RULE_BASED_FALLBACKS_PER_STEP", "ORCHESTRAI_CROSS_CHECK",
            "ORCHESTRAI_MAX_GRAPH_STEPS", "SIM_LATENCY_MS_RANGE", "TIMEOUT_MS")},
        "software": {"python": platform.python_version(), "platform": platform.platform(),
                     "machine": platform.machine()}
                    | {name: version(name) for name in PACKAGES},
        "git_commit": _git_commit(),
    }
    (args.out / "run_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n",
                                                encoding="utf-8")

    wide = summary.pivot(index="metric", columns="pipeline", values="mean")[list(PIPELINES)]
    print(f"{metadata['experiment_id']}: {args.replications} datasets x {args.size} requests "
          f"x {len(PIPELINES)} pipelines = {len(rows)} runs")
    print(wide.round(4).to_string())
    print(f"\nwrote results to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
