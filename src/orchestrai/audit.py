"""AuditLogger that records one AuditEvent per step and writes JSONL.

Every pipeline logs through this class, so all three produce the same event format and the
benchmark can count and compare their audit trails.

Summaries describe *what* was passed, never the values: give ``input_summary`` /
``output_summary`` a mapping or a list of names and only the names are recorded, e.g.
``fields=[name,dob]``. Plain strings are kept as written but cut to
``config.AUDIT_SUMMARY_MAX_CHARS``.
"""

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from orchestrai import config
from orchestrai.clock import Clock, now
from orchestrai.schemas import AuditEvent, AuditEventType, ErrorCode, PipelineName

Summary = str | Mapping[str, object] | Iterable[str] | None


def summarize(value: Summary, label: str = "fields") -> str | None:
    """Turn ``value`` into a short summary that never contains field values.

    - ``None`` -> ``None``
    - a mapping -> ``"<label>=[key1,key2]"`` (keys only)
    - a list/tuple/set of names -> ``"<label>=[a,b]"``
    - a string -> the string itself, truncated to ``AUDIT_SUMMARY_MAX_CHARS``
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        names = list(value.keys()) if isinstance(value, Mapping) else list(value)
        text = f"{label}=[{','.join(str(n) for n in names)}]"
    limit = config.AUDIT_SUMMARY_MAX_CHARS
    return text if len(text) <= limit else text[: limit - 1] + "…"


class AuditLogger:
    """Collects the audit trail of one pipeline run on one case."""

    def __init__(self, request_id: str, pipeline: PipelineName | str, clock: Clock = now) -> None:
        self.request_id = request_id
        self.pipeline = PipelineName(pipeline)
        self._clock = clock
        self._events: list[AuditEvent] = []

    def log(
        self,
        component: str,
        agent_id: str | None,
        event: AuditEventType | str,
        status: str,
        reason_code: ErrorCode | str | None = None,
        attempt: int = 1,
        latency_ms: int = 0,
        state_version: int | None = None,
        next_action: str | None = None,
        input_summary: Summary = None,
        output_summary: Summary = None,
    ) -> AuditEvent:
        """Record one event and return it. ``event_id`` counts up from 1 within this run."""
        record = AuditEvent(
            request_id=self.request_id,
            pipeline=self.pipeline,
            event_id=len(self._events) + 1,
            timestamp=self._clock(),
            component=component,
            agent_id=agent_id,
            event=event,
            status=status,
            reason_code=reason_code,
            attempt=attempt,
            latency_ms=latency_ms,
            state_version=state_version,
            next_action=next_action,
            input_summary=summarize(input_summary),
            output_summary=summarize(output_summary),
        )
        self._events.append(record)
        return record.model_copy()

    def events(self) -> list[AuditEvent]:
        """Copies of every event so far, in order (changing them does not change the log)."""
        return [event.model_copy() for event in self._events]

    def write_jsonl(self, path: Path | str) -> Path:
        """Write the events to ``path`` as JSON Lines (one per line, UTF-8); return the path."""
        return write_jsonl(self._events, path)


def write_jsonl(events: Iterable[AuditEvent], path: Path | str) -> Path:
    """Write ``events`` to ``path`` as JSON Lines, creating parent folders as needed."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        for event in events:
            handle.write(event.model_dump_json() + "\n")
    return target


def read_jsonl(path: Path | str) -> list[AuditEvent]:
    """Read an audit JSONL file back into validated events (blank lines are skipped)."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [AuditEvent.model_validate(json.loads(line)) for line in lines if line.strip()]
