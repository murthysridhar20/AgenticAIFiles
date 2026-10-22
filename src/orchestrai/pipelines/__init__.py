"""Orchestration pipelines compared in the benchmark."""

from orchestrai.pipelines.base import Pipeline
from orchestrai.pipelines.sequential import SequentialPipeline

# Pipelines that exist so far; rule_based and orchestrai are added in later phases.
PIPELINES: dict[str, type[Pipeline]] = {
    "sequential": SequentialPipeline,
}


def get_pipeline(name: str) -> Pipeline:
    """Create the pipeline called ``name``."""
    try:
        return PIPELINES[name]()
    except KeyError:
        raise ValueError(f"unknown pipeline {name!r}; available: {sorted(PIPELINES)}") from None
