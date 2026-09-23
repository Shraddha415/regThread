"""Unit-test isolation.

`Settings(_env_file=None)` stops the *file* being read, but pydantic-settings still reads the process
environment — so a developer with `LLM_MODEL` or `CONTACT_EMAIL` exported got different results from
CI, and the `make()` helper's docstring promising isolation was not true.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from regthreads.settings import Settings, reset_settings_cache


@pytest.fixture(autouse=True)
def isolate_settings_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove every variable Settings would read, for the duration of each unit test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    # get_settings() is lru_cached for the life of the process (D-011), so without this a test that
    # writes its own .env silently gets whatever an earlier test constructed.
    reset_settings_cache()
    yield
    reset_settings_cache()
