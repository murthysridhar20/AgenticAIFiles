"""Pipeline protocol: run(case_view) -> FinalResult.

Every pipeline takes a ``CaseView`` (never the ground truth) and returns a ``FinalResult``
whose final status comes from the shared ``rules.decide_final_status``.
"""

from typing import Protocol, runtime_checkable

from orchestrai.schemas import CaseView, FinalResult, PipelineName


@runtime_checkable
class Pipeline(Protocol):
    """One orchestration approach being compared."""

    name: PipelineName

    def run(self, case_view: CaseView, run_idx: int = 0) -> FinalResult:
        """Process one case. ``run_idx`` separates benchmark repetitions (it seeds latency)."""
        ...
