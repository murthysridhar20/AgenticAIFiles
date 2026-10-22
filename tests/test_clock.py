"""Tests for the fixed, injectable clock."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from orchestrai import clock, config


def test_now_defaults_to_test_clock() -> None:
    assert clock.now() == config.TEST_CLOCK
    assert clock.now() == datetime(2026, 1, 1, tzinfo=UTC)


def test_frozen_overrides_and_restores() -> None:
    later = config.TEST_CLOCK + timedelta(days=1)
    with clock.frozen(later):
        assert clock.now() == later
    assert clock.now() == config.TEST_CLOCK


def test_frozen_restores_after_exception() -> None:
    with pytest.raises(RuntimeError), clock.frozen(config.TEST_CLOCK + timedelta(hours=1)):
        raise RuntimeError("boom")
    assert clock.now() == config.TEST_CLOCK


def test_fixed_clock_is_constant_and_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    c = clock.fixed(datetime(2026, 1, 1, 5, 30, tzinfo=ist))
    assert c() == c() == config.TEST_CLOCK
    assert c().tzinfo == UTC


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        clock.fixed(datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="naive"), clock.frozen(datetime(2026, 1, 1)):
        pass
