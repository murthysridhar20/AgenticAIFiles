"""Orchestration pipelines compared in the benchmark."""

from orchestrai.pipelines.base import Pipeline
from orchestrai.pipelines.orchestrai import OrchestrAIPipeline
from orchestrai.pipelines.rule_based import RuleBasedPipeline
from orchestrai.pipelines.sequential import SequentialPipeline

# The three orchestration approaches, behind the same ``run(case_view) -> FinalResult``.
PIPELINES: dict[str, type[Pipeline]] = {
    "sequential": SequentialPipeline,
    "rule_based": RuleBasedPipeline,
    "orchestrai": OrchestrAIPipeline,
}


def get_pipeline(name: str) -> Pipeline:
    """Create the pipeline called ``name``."""
    try:
        return PIPELINES[name]()
    except KeyError:
        raise ValueError(f"unknown pipeline {name!r}; available: {sorted(PIPELINES)}") from None
