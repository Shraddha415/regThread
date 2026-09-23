"""Unit-test isolation.

`Settings(_env_file=None)` stops the *file* being read, but pydantic-settings still reads the process
environment — so a developer with `LLM_MODEL` or `CONTACT_EMAIL` exported got different results from
CI, and the `make()` helper's docstring promising isolation was not true.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from regthreads.settings import PROVIDER_CREDENTIAL_ENV, Settings, reset_settings_cache


@pytest.fixture(autouse=True)
def isolate_settings_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Remove every variable Settings would read, for the duration of each unit test."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    # Provider credentials are not Settings fields (§13.4-7) but they ARE read from the environment by
    # `missing_provider_credential`, and `load_dotenv_into_environ()` — which the CLI callback runs —
    # exports the repo's own .env into os.environ for the rest of the pytest process. Without this, a
    # CLI test leaks GOOGLE_APPLICATION_CREDENTIALS into every test that follows it.
    for names in PROVIDER_CREDENTIAL_ENV.values():
        for variable in names:
            monkeypatch.delenv(variable, raising=False)
    # get_settings() is lru_cached for the life of the process (D-011), so without this a test that
    # writes its own .env silently gets whatever an earlier test constructed.
    reset_settings_cache()
    yield
    reset_settings_cache()
