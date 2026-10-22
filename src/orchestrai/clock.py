"""Fixed, injectable clock so every run uses the same timestamps.

Code that needs the time takes a ``Clock`` (any zero-argument callable returning an aware
UTC datetime) and defaults to :func:`now`. :func:`now` returns ``config.TEST_CLOCK`` unless
a test overrides it with :func:`frozen`.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from orchestrai import config

Clock = Callable[[], datetime]

_override: datetime | None = None


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` converted to UTC; reject naive datetimes."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetime: timestamps must be timezone-aware UTC")
    return value.astimezone(UTC)


def now() -> datetime:
    """Return the current simulated time: the override if set, else ``config.TEST_CLOCK``."""
    return _override if _override is not None else config.TEST_CLOCK


def fixed(value: datetime) -> Clock:
    """Return a clock that always reports ``value`` (converted to UTC)."""
    frozen_value = ensure_utc(value)
    return lambda: frozen_value


@contextmanager
def frozen(value: datetime) -> Iterator[None]:
    """Temporarily make :func:`now` return ``value``; restores the previous time on exit."""
    global _override
    previous = _override
    _override = ensure_utc(value)
    try:
        yield
    finally:
        _override = previous
