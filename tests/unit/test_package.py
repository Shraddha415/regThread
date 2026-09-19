"""Smoke test: the package imports and exposes a version (keeps CI green from the first commit)."""

import regthreads


def test_version_is_exposed() -> None:
    assert regthreads.__version__ == "0.1.0"
