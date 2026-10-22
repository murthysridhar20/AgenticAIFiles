"""Tests for the AuditLogger and JSONL audit files."""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from orchestrai import config
from orchestrai.audit import AuditLogger, read_jsonl, summarize, write_jsonl
from orchestrai.clock import fixed


def make_logger(**kwargs) -> AuditLogger:
    return AuditLogger("CASE-001", "sequential", **kwargs)


def log_step(logger: AuditLogger, event: str = "step_started", **kwargs):
    return logger.log("extract", "ocr_primary", event, "started", **kwargs)


# --------------------------------------------------------------- event ids


def test_event_ids_count_up_from_one() -> None:
    logger = make_logger()
    ids = [log_step(logger).event_id for _ in range(5)]
    assert ids == [1, 2, 3, 4, 5]
    assert [e.event_id for e in logger.events()] == ids


def test_each_run_has_its_own_counter() -> None:
    first, second = make_logger(), AuditLogger("CASE-002", "orchestrai")
    log_step(first)
    log_step(first)
    assert log_step(second).event_id == 1


def test_rejected_event_does_not_use_up_an_id() -> None:
    logger = make_logger()
    log_step(logger)
    with pytest.raises(ValidationError):
        log_step(logger, event="step_exploded")
    with pytest.raises(ValidationError):
        log_step(logger, reason_code="HTTP_500")
    assert log_step(logger).event_id == 2
    assert len(logger.events()) == 2


def test_unknown_pipeline_is_rejected() -> None:
    with pytest.raises(ValueError):
        AuditLogger("CASE-001", "magic_pipeline")


# ------------------------------------------------------------ event content


def test_defaults_match_the_log_signature() -> None:
    event = log_step(make_logger())
    assert (event.request_id, event.pipeline, event.component, event.agent_id) == (
        "CASE-001", "sequential", "extract", "ocr_primary")
    assert event.attempt == 1
    assert event.latency_ms == 0
    assert event.reason_code is None
    assert event.state_version is None
    assert event.next_action is None
    assert event.input_summary is None and event.output_summary is None


def test_logger_reproduces_the_documented_example() -> None:
    """The AuditEvent example in docs/schemas.md section 6, produced through the logger."""
    logger = AuditLogger("CASE-003", "sequential")
    for _ in range(6):
        log_step(logger)
    event = logger.log(
        "verification_connector", "mock_connector_a", "service_unavailable", "failed",
        reason_code="HTTP_503", latency_ms=1200, next_action="stop",
        input_summary=["name", "dob", "licence_number"],
    )
    assert json.loads(event.model_dump_json()) == {
        "request_id": "CASE-003", "pipeline": "sequential", "event_id": 7,
        "timestamp": "2026-01-01T00:00:00Z", "component": "verification_connector",
        "agent_id": "mock_connector_a", "event": "service_unavailable", "status": "failed",
        "reason_code": "HTTP_503", "attempt": 1, "latency_ms": 1200,
        "state_version": None, "next_action": "stop",
        "input_summary": "fields=[name,dob,licence_number]", "output_summary": None,
    }


def test_events_returns_copies() -> None:
    logger = make_logger()
    log_step(logger)
    logger.events()[0].status = "tampered"
    returned = log_step(logger)
    returned.status = "tampered"
    assert [e.status for e in logger.events()] == ["started", "started"]


# --------------------------------------------------------------- timestamps


def test_default_timestamp_is_the_test_clock() -> None:
    assert log_step(make_logger()).timestamp == config.TEST_CLOCK


def test_timestamp_comes_from_the_injected_clock_in_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    logger = make_logger(clock=fixed(datetime(2026, 3, 1, 10, 0, tzinfo=ist)))
    event = log_step(logger)
    assert event.timestamp == datetime(2026, 3, 1, 4, 30, tzinfo=UTC)
    assert json.loads(event.model_dump_json())["timestamp"] == "2026-03-01T04:30:00Z"


def test_timestamps_follow_a_moving_clock() -> None:
    times = iter([config.TEST_CLOCK + timedelta(seconds=s) for s in range(3)])
    logger = make_logger(clock=lambda: next(times))
    stamps = [log_step(logger).timestamp for _ in range(3)]
    assert stamps == sorted(stamps)
    assert len(set(stamps)) == 3


# ---------------------------------------------------------------- summaries


def test_mapping_summary_records_keys_never_values() -> None:
    event = log_step(make_logger(), input_summary={"name": "Asha Example", "dob": "1994-06-12"})
    assert event.input_summary == "fields=[name,dob]"
    assert "Asha" not in event.model_dump_json()
    assert "1994" not in event.model_dump_json().replace("2026", "")


def test_list_summary_records_names() -> None:
    event = log_step(make_logger(), output_summary=("checks", "missing_fields"))
    assert event.output_summary == "fields=[checks,missing_fields]"


def test_long_string_summary_is_truncated() -> None:
    event = log_step(make_logger(), output_summary="x" * 500)
    assert event.output_summary is not None
    assert len(event.output_summary) == config.AUDIT_SUMMARY_MAX_CHARS
    assert event.output_summary.endswith("…")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ({}, "fields=[]"),
        ("short note", "short note"),
        (["a", "b"], "fields=[a,b]"),
    ],
)
def test_summarize(value, expected) -> None:
    assert summarize(value) == expected


def test_summarize_label() -> None:
    assert summarize(["POLICY-DL-01"], label="evidence") == "evidence=[POLICY-DL-01]"


# -------------------------------------------------------------------- JSONL


def filled_logger() -> AuditLogger:
    logger = make_logger()
    log_step(logger)
    logger.log("extract", "ocr_primary", "step_failed", "low_confidence",
               reason_code="LOW_CONFIDENCE", latency_ms=512, next_action="stop",
               output_summary={"ocr_fields": {}, "ocr_confidence": 0.31})
    logger.log("pipeline", None, "final_decision", "failed", next_action="stop")
    return logger


def test_jsonl_round_trips(tmp_path: Path) -> None:
    logger = filled_logger()
    path = logger.write_jsonl(tmp_path / "CASE-001.audit.jsonl")
    assert read_jsonl(path) == logger.events()


def test_jsonl_has_one_json_object_per_line(tmp_path: Path) -> None:
    path = filled_logger().write_jsonl(tmp_path / "audit.jsonl")
    raw = path.read_bytes()
    assert b"\r\n" not in raw  # same bytes on every OS
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 3
    assert [json.loads(line)["event_id"] for line in lines] == [1, 2, 3]


def test_write_creates_parent_folders(tmp_path: Path) -> None:
    path = filled_logger().write_jsonl(tmp_path / "runs" / "sequential" / "CASE-001.audit.jsonl")
    assert path.is_file()


def test_empty_log_writes_empty_file(tmp_path: Path) -> None:
    path = make_logger().write_jsonl(tmp_path / "empty.jsonl")
    assert path.read_text(encoding="utf-8") == ""
    assert read_jsonl(path) == []


def test_write_jsonl_function_matches_method(tmp_path: Path) -> None:
    logger = filled_logger()
    a = logger.write_jsonl(tmp_path / "a.jsonl")
    b = write_jsonl(logger.events(), tmp_path / "b.jsonl")
    assert a.read_bytes() == b.read_bytes()


def test_read_rejects_a_tampered_line(tmp_path: Path) -> None:
    path = filled_logger().write_jsonl(tmp_path / "audit.jsonl")
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"step_failed"', '"step_vanished"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        read_jsonl(path)
