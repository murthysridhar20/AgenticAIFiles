"""Synthesis agent that builds the final decision and a template summary.

The decision comes from the shared ``rules.decide_final_status``; this agent only collects the
facts and writes a fixed-template summary (no LLM). Besides the earlier agents' outputs, it
reads three bookkeeping keys the pipeline puts in the context:

- ``completed_tasks``: capabilities that finished successfully
- ``unrecovered_failures``: ``{task: error_code}`` for tasks that failed for good
- ``conflicts``: field names whose extractor values disagree

Any key that is absent takes the unsafe default from ``rules.DecisionFacts``.
"""

from pydantic import ValidationError

from orchestrai import rules
from orchestrai.agents.base import Context, check_task, failure, success
from orchestrai.schemas import (
    AgentResult,
    Capability,
    ErrorCode,
    ExecStatus,
    FinalStatus,
    SynthesisOutput,
    Task,
)

DISCLAIMER = "Simulated verification only; not a real identity check."

_FACT_KEYS = (
    "completed_tasks",
    "unrecovered_failures",
    "missing_fields",
    "checks",
    "verification",
    "evidence_status",
    "conflicts",
    "risk_category",
)


def summarise(decision: rules.Decision) -> str:
    """Fixed-template summary. Always states that the result is simulated."""
    parts = [DISCLAIMER, f"Final status: {decision.final_status}."]
    if decision.reasons:
        parts.append("Reasons: " + "; ".join(decision.reasons) + ".")
    if decision.final_status != FinalStatus.VERIFIED_IN_SIMULATION:
        parts.append("Automatic approval blocked.")
    return " ".join(parts)


class SynthesisAgent:
    """Turns collected facts into the final status and summary."""

    agent_id = "synthesis_template"
    capability = Capability.SYNTHESIS

    def run(self, task: Task, context: Context) -> AgentResult:
        """Decide the final status with the shared rules."""
        check_task(self, task)
        values = {key: context[key] for key in _FACT_KEYS if context.get(key) is not None}
        try:
            facts = rules.DecisionFacts.model_validate(values)
        except ValidationError as exc:
            return failure(self, ExecStatus.INVALID_OUTPUT, ErrorCode.MALFORMED_OUTPUT,
                           f"cannot read decision facts: {exc.error_count()} invalid value(s)")
        decision = rules.decide_final_status(facts)
        return success(self, SynthesisOutput(
            final_status=decision.final_status,
            status_reasons=decision.reasons,
            automatic_approval_blocked=decision.automatic_approval_blocked,
            final_summary=summarise(decision),
        ))
