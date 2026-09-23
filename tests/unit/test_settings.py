"""§13.3 settings validators. No network, no .env — every case builds Settings explicitly."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from regthreads.settings import ConfigError, Settings


def make(**overrides: object) -> Settings:
    """Settings with the ambient .env ignored, so a developer's local file cannot change a result."""
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


# ---------------------------------------------------------------- provider prefix
@pytest.mark.parametrize(
    "model",
    ["vertex_ai/gemini-2.5-flash", "anthropic/claude-haiku-4-5", "gemini/gemini-2.5-flash", ""],
)
def test_model_strings_with_a_provider_prefix_are_accepted(model: str) -> None:
    make(llm_model=model, vertexai_project="p", vertexai_location="l")


@pytest.mark.parametrize("model", ["claude-haiku-4-5", "gpt-4o", "gemini-2.5-flash"])
def test_model_string_without_a_provider_prefix_is_rejected(model: str) -> None:
    with pytest.raises(ValidationError, match="provider"):
        make(llm_model=model)


# ---------------------------------------------------------------- vertex project/location
def test_vertex_model_requires_project_and_location() -> None:
    with pytest.raises(ValidationError, match="VERTEXAI_PROJECT, VERTEXAI_LOCATION"):
        make(llm_model="vertex_ai/gemini-2.5-flash")


def test_vertex_model_requires_location_when_only_project_is_set() -> None:
    with pytest.raises(ValidationError, match="VERTEXAI_LOCATION"):
        make(llm_model="vertex_ai/gemini-2.5-flash", vertexai_project="proj")


def test_vertex_check_also_covers_the_light_and_fallback_models() -> None:
    """A vertex model reached only through LLM_FALLBACK_MODELS still needs the project and region."""
    with pytest.raises(ValidationError, match="VERTEXAI_PROJECT"):
        make(llm_model="anthropic/claude-haiku-4-5", llm_fallback_models="vertex_ai/gemini-2.5-flash")


def test_non_vertex_model_needs_no_vertex_variables() -> None:
    s = make(llm_model="anthropic/claude-haiku-4-5")
    assert s.llm_model == "anthropic/claude-haiku-4-5"


# ---------------------------------------------------------------- price overrides (§5.6)
def test_price_overrides_must_come_in_pairs() -> None:
    with pytest.raises(ValidationError, match="together"):
        make(llm_price_input_per_mtok=1.0)
    with pytest.raises(ValidationError, match="together"):
        make(llm_price_output_per_mtok=5.0)


def test_both_price_overrides_together_are_accepted() -> None:
    s = make(llm_price_input_per_mtok=1.0, llm_price_output_per_mtok=5.0)
    assert s.llm_price_input_per_mtok == 1.0


# ---------------------------------------------------------------- budgets
@pytest.mark.parametrize("field", ["llm_daily_budget_usd", "llm_monthly_budget_usd"])
def test_budgets_cannot_be_negative(field: str) -> None:
    with pytest.raises(ValidationError):
        make(**{field: -0.01})


def test_a_zero_budget_is_legal_and_means_rules_only(field: str = "llm_daily_budget_usd") -> None:
    """Phase 2 DoD tests the cap=$0.00 path, so zero must validate rather than raise."""
    assert make(**{field: 0.0}).llm_daily_budget_usd == 0.0


# ---------------------------------------------------------------- contact email (§NFR-4)
@pytest.mark.parametrize("bad", ["not-an-email", "a@b", "@example.com", "a b@example.com"])
def test_malformed_contact_email_is_rejected(bad: str) -> None:
    with pytest.raises(ValidationError, match="CONTACT_EMAIL"):
        make(contact_email=bad)


def test_require_contact_email_rejects_the_env_example_placeholder() -> None:
    with pytest.raises(ConfigError, match="CONTACT_EMAIL"):
        make(contact_email="you@example.com").require_contact_email()


def test_require_contact_email_rejects_an_empty_value() -> None:
    with pytest.raises(ConfigError, match="CONTACT_EMAIL"):
        make().require_contact_email()


def test_require_contact_email_returns_a_real_address() -> None:
    assert make(contact_email="ops@regthreads.test").require_contact_email() == "ops@regthreads.test"


# ---------------------------------------------------------------- point-of-use guards
def test_require_llm_model_points_at_the_probe() -> None:
    with pytest.raises(ConfigError, match="llm probe"):
        make().require_llm_model()


def test_require_api_key_rejects_the_placeholder() -> None:
    with pytest.raises(ConfigError, match="API_KEY"):
        make(api_key="change-me-32-random-bytes").require_api_key()


def test_prod_rejects_a_short_api_key() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        make(app_env="prod", api_key="short")


def test_prod_accepts_a_long_api_key() -> None:
    key = "x" * 32
    assert make(app_env="prod", api_key=key).require_api_key() == key


def test_dev_tolerates_a_missing_api_key_so_the_cli_still_runs() -> None:
    assert make(app_env="dev").app_env == "dev"


# ---------------------------------------------------------------- derived accessors
def test_fallback_models_splits_and_strips() -> None:
    s = make(llm_model="anthropic/a", llm_fallback_models=" anthropic/b , anthropic/c ,")
    assert s.fallback_models == ("anthropic/b", "anthropic/c")


def test_fallback_models_is_empty_when_unset() -> None:
    assert make().fallback_models == ()


def test_light_model_falls_back_to_the_main_model() -> None:
    assert make(llm_model="anthropic/a").light_model == "anthropic/a"


def test_light_model_is_used_when_set() -> None:
    assert make(llm_model="anthropic/a", llm_model_light="anthropic/b").light_model == "anthropic/b"


# ---------------------------------------------------------------- §13.4-7
def test_google_application_credentials_is_not_a_setting() -> None:
    """LiteLLM reads it from the process environment; application code must never hold it (§5.6)."""
    assert "google_application_credentials" not in Settings.model_fields


def test_secrets_do_not_leak_through_repr() -> None:
    s = make(api_key="super-secret-value", smtp_password="hunter2", telegram_bot_token="bot:token")
    blob = repr(s)
    assert "super-secret-value" not in blob
    assert "hunter2" not in blob
    assert "bot:token" not in blob


# ---------------------------------------------------------------- .env.example round-trip
def test_env_example_parses_as_shipped(repo_root: Path) -> None:
    """The template a new developer copies must validate unmodified, or the first run fails on a
    config error rather than on the thing they were actually trying to do."""
    s = Settings(_env_file=repo_root / ".env.example")  # type: ignore[call-arg]
    assert s.llm_model == ""  # VERIFY: no guessed model id ships in the template
    assert s.contact_email == ""  # OWNER must supply one before any fetch
    assert s.llm_price_input_per_mtok is None
    assert s.llm_daily_budget_usd == 0.50
    assert s.pipeline_tick_minutes == 10


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_price_override_reads_as_no_override(blank: str) -> None:
    assert make(llm_price_input_per_mtok=blank, llm_price_output_per_mtok=blank).llm_price_input_per_mtok is None


# ---------------------------------------------------------------- provider credentials (§13.4-7)
def test_provider_credentials_are_never_settings_fields() -> None:
    """The credential itself must not live on the settings object; only its *presence* is checked."""
    for name in ("gemini_api_key", "google_application_credentials", "anthropic_api_key", "openai_api_key"):
        assert name not in Settings.model_fields


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini/gemini-2.5-flash", "GEMINI_API_KEY"),
        ("vertex_ai/gemini-2.5-flash", "GOOGLE_APPLICATION_CREDENTIALS"),
        ("anthropic/claude-haiku-4-5", "ANTHROPIC_API_KEY"),
        ("", None),
        ("someprovider/model", None),
    ],
)
def test_the_missing_credential_is_named_per_provider(model: str, expected: str | None) -> None:
    s = make(llm_model=model, vertexai_project="p", vertexai_location="l")
    assert s.missing_provider_credential() == expected


def test_a_present_credential_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert make(llm_model="gemini/gemini-2.5-flash").missing_provider_credential() is None


def test_the_credential_check_accepts_the_google_api_key_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM honours GOOGLE_API_KEY as well as GEMINI_API_KEY; either satisfies the check."""
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-real-key")
    assert make(llm_model="gemini/gemini-2.5-flash").missing_provider_credential() is None


def test_the_credential_check_can_target_a_candidate_model() -> None:
    """`llm probe --model <candidate>` screens before anything is written to .env."""
    s = make()  # LLM_MODEL unset
    assert s.missing_provider_credential() is None
    assert s.missing_provider_credential("gemini/gemini-2.5-flash") == "GEMINI_API_KEY"
