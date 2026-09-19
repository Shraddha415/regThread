"""Unit-test isolation.

`Settings(_env_file=None)` stops the *file* being read, but pydantic-settings still reads the process
environment — so a developer with `LLM_MODEL` or `CONTACT_EMAIL` exported got different results from
CI, and the `make()` helper's docstring promising isolation was not true.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from regthreads.settings import Settings


@pytest.fixture(autouse=True)
def isolate_settings_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove every variable Settings would read, for the duration of each unit test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    yield
