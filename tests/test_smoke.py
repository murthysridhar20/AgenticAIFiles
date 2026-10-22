"""Smoke test: the package installs and imports."""

import orchestrai


def test_package_imports() -> None:
    """The orchestrai package is importable and has a version."""
    assert orchestrai.__version__
