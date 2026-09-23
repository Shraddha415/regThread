"""Typed application configuration (BLUEPRINT §13.2 variables, §13.3 item 1).

Nothing else in the codebase reads ``os.environ``. Import :func:`get_settings` instead.

Two rules from §13.4 shape this module:

* **§13.4-7 / §5.6** — ``GOOGLE_APPLICATION_CREDENTIALS`` is deliberately *not* a field here. LiteLLM
  reads it straight from the process environment and application code never touches it.
  ``VERTEXAI_PROJECT`` / ``VERTEXAI_LOCATION`` *are* declared, because §13.3 requires a validator that
  refuses a ``vertex_ai/`` model with either one missing — but they are only ever checked for presence,
  never passed to a provider.
* **§10** — secret-bearing values are :class:`~pydantic.SecretStr` so they cannot land in a log line or a
  traceback by accident. ``logging.py`` redacts them a second time by key name.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Matches a local-part@domain.tld well enough to catch a forgotten placeholder; real deliverability is
# not our problem, being reachable by a site admin is (§NFR-4).
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Values shipped in .env.example that must never reach a live request.
_PLACEHOLDER_EMAILS = frozenset({"you@example.com", "contact@example.com"})
_PLACEHOLDER_API_KEYS = frozenset({"change-me-32-random-bytes"})

#: The environment variable LiteLLM authenticates each provider with. These are never declared as
#: settings fields and their values are never read (§13.4-7) — only their presence is checked, so a
#: missing credential is reported by name instead of surfacing as an opaque provider error.
#: Several providers accept more than one name; the first is the one we tell the operator to set.
PROVIDER_CREDENTIAL_ENV: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "vertex_ai": ("GOOGLE_APPLICATION_CREDENTIALS",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}


#: Fields where an empty string is a meaningful value rather than "unset". Everything else treats a
#: blank .env line as absent, so the default applies. Computed after the class body is defined.
_STRINGISH_FIELDS: frozenset[str] = frozenset()


class ConfigError(RuntimeError):
    """A setting required by the operation being attempted is missing or is still a placeholder."""


class Settings(BaseSettings):
    """Every environment variable in §13.2, typed.

    Operationally required values (``CONTACT_EMAIL``, ``API_KEY``, ``LLM_MODEL``) default to empty
    rather than being mandatory fields, so that ``regthreads --help`` and the unit suite work in a bare
    checkout. Each one is enforced at its point of use by the ``require_*`` accessors below, which raise
    :class:`ConfigError` with an actionable message.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # .env also carries POSTGRES_*/GOOGLE_* consumed by Compose and LiteLLM, not by us
    )

    # ------------------------------------------------------------------ database
    database_url: str = "postgresql+psycopg://regthreads:regthreads@localhost:5432/regthreads"

    # ------------------------------------------------------------------ app
    app_env: Literal["dev", "prod"] = "dev"
    api_key: SecretStr = SecretStr("")
    # Bound inside the Compose network; §10 puts TLS / basic auth in front if the app is ever exposed.
    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65535)
    tz: str = "Asia/Kolkata"
    data_dir: Path = Path("/app/data")
    contact_email: str = ""
    #: Project URL for the outbound User-Agent. §4.2 writes it as `https://github.com/<owner>/regthreads`
    #: but no variable in §13.2 supplies the owner, so it is configurable and omitted when empty —
    #: NFR-4 requires a contact address, not a URL.
    repo_url: str = ""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # ------------------------------------------------------------------ LLM (§5.6)
    llm_model: str = ""
    llm_model_light: str = ""
    llm_fallback_models: str = ""
    llm_structured_output: Literal["auto", "native", "prompt"] = "auto"
    llm_enable_prompt_cache: bool = True
    llm_max_input_chars: int = Field(default=24_000, gt=0)
    llm_max_output_tokens: int = Field(default=1_200, gt=0)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_timeout_s: int = Field(default=120, gt=0)
    llm_num_retries: int = Field(default=3, ge=0)
    llm_daily_budget_usd: float = Field(default=0.50, ge=0.0)
    llm_monthly_budget_usd: float = Field(default=10.0, ge=0.0)
    llm_price_input_per_mtok: float | None = Field(default=None, ge=0.0)
    llm_price_output_per_mtok: float | None = Field(default=None, ge=0.0)
    llm_batch_backend: Literal["sequential", "vertex", "anthropic"] = "sequential"
    llm_backfill_rpm: int = Field(default=20, gt=0)
    extraction_version: int = Field(default=1, ge=0)

    # Presence-checked only, never consumed — see the module docstring.
    vertexai_project: str = ""
    vertexai_location: str = ""

    # ------------------------------------------------------------------ embeddings
    embed_model: str = "BAAI/bge-small-en-v1.5"
    fastembed_cache_path: Path = Path("/app/data/models")

    # ------------------------------------------------------------------ digest delivery (all optional)
    digest_hour_ist: int = Field(default=8, ge=0, le=23)
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    digest_email_to: str = ""
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""

    # ------------------------------------------------------------------ scheduler
    scheduler_enabled: bool = True
    pipeline_tick_minutes: int = Field(default=10, gt=0)

    # ------------------------------------------------------------------ validators
    @model_validator(mode="before")
    @classmethod
    def _blank_means_unset_for_non_string_fields(cls, data: Any) -> Any:
        """``SMTP_PORT=`` in a .env file arrives as ``""``, not as absent.

        Pydantic then fails to parse it as an int and the whole CLI dies — including
        ``regthreads db --help`` — with a message that never mentions .env. Blank values are therefore
        dropped for every non-string field so the declared default applies.

        Strings keep their blanks on purpose: ``CONTACT_EMAIL=`` genuinely means "not set yet", and the
        ``require_*`` accessors depend on being able to see that.
        """
        if not isinstance(data, dict):
            return data
        return {
            key: value
            for key, value in data.items()
            if not (
                isinstance(value, str)
                and not value.strip()
                and key.lower() in cls.model_fields
                and key.lower() not in _STRINGISH_FIELDS
            )
        }

    @field_validator("tz")
    @classmethod
    def _tz_is_a_real_zone(cls, v: str) -> str:
        """§13.4-10: TZ reaches ZoneInfo and APScheduler. A typo should fail at startup, not at 08:00."""
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"TZ is not a known timezone: {v!r}") from exc
        return v

    @field_validator("contact_email")
    @classmethod
    def _contact_email_shape(cls, v: str) -> str:
        if v and not _EMAIL_RE.match(v):
            raise ValueError(f"CONTACT_EMAIL is not an email address: {v!r}")
        return v

    @field_validator("llm_model", "llm_model_light")
    @classmethod
    def _model_has_provider_prefix(cls, v: str) -> str:
        """§13.3: a LiteLLM model string is ``<provider>/<model>``; a bare name routes nowhere useful."""
        if v and "/" not in v:
            raise ValueError(f"LLM model string must be '<provider>/<model>', got {v!r}")
        return v

    @model_validator(mode="after")
    def _vertex_needs_project_and_location(self) -> Settings:
        """§13.3: a ``vertex_ai/`` model without a project or region fails deep inside LiteLLM.

        Fail here instead, with a message naming the missing variable. Presence only — the values are
        never read back out of this object (§13.4-7).
        """
        models = [m for m in (self.llm_model, self.llm_model_light, *self.fallback_models) if m]
        if any(m.startswith("vertex_ai/") for m in models):
            missing = [
                name
                for name, value in (
                    ("VERTEXAI_PROJECT", self.vertexai_project),
                    ("VERTEXAI_LOCATION", self.vertexai_location),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    f"{', '.join(missing)} must be set when an LLM model uses the 'vertex_ai/' provider "
                    "(see docs/BLUEPRINT.md §13.2 and Appendix A V16)"
                )
        return self

    @model_validator(mode="after")
    def _price_overrides_come_in_pairs(self) -> Settings:
        """§5.6: a half-configured override cannot price a call, and an unpriced call halts extraction."""
        has_in = self.llm_price_input_per_mtok is not None
        has_out = self.llm_price_output_per_mtok is not None
        if has_in != has_out:
            raise ValueError(
                "LLM_PRICE_INPUT_PER_MTOK and LLM_PRICE_OUTPUT_PER_MTOK must be set together or not at all"
            )
        return self

    @model_validator(mode="after")
    def _prod_requires_real_secrets(self) -> Settings:
        """§10: a 32-byte key is the only thing standing in front of the write endpoints in prod."""
        if self.app_env == "prod":
            key = self.api_key.get_secret_value()
            if len(key) < 32 or key in _PLACEHOLDER_API_KEYS:
                raise ValueError("APP_ENV=prod requires an API_KEY of at least 32 characters")
        return self

    # ------------------------------------------------------------------ derived accessors
    @property
    def fallback_models(self) -> tuple[str, ...]:
        """``LLM_FALLBACK_MODELS`` split into a tuple; empty when unset (§5.6)."""
        return tuple(m.strip() for m in self.llm_fallback_models.split(",") if m.strip())

    @property
    def light_model(self) -> str:
        """Model for §5.7 thread summaries and §5.8 light extraction; defaults to ``LLM_MODEL``."""
        return self.llm_model_light or self.llm_model

    def require_contact_email(self) -> str:
        """§NFR-4: every outbound request carries a reachable contact address in its User-Agent."""
        if not self.contact_email or self.contact_email in _PLACEHOLDER_EMAILS:
            raise ConfigError(
                "CONTACT_EMAIL must be set to a real address before fetching from any source "
                "(it goes into the outbound User-Agent — docs/SYSTEM_DESIGN.md §4.2)"
            )
        return self.contact_email

    def missing_provider_credential(self, model: str | None = None) -> str | None:
        """The credential variable LiteLLM will need but cannot find, or ``None``.

        Presence only: the value is never read, never stored and never passed anywhere (§13.4-7).
        LiteLLM authenticates itself from the process environment; this exists so that
        ``regthreads llm probe`` can say *"GEMINI_API_KEY is not set"* instead of relaying whichever
        401 the provider happens to return.

        Args:
            model: check this model instead of ``LLM_MODEL`` — used by ``llm probe --model``, which
                screens a candidate before anything is written to ``.env``.
        """
        target = model or self.llm_model
        provider = target.split("/", 1)[0] if "/" in target else ""
        candidates = PROVIDER_CREDENTIAL_ENV.get(provider)
        if not candidates:
            return None
        return None if any(os.environ.get(name) for name in candidates) else candidates[0]

    def require_llm_model(self) -> str:
        """§5.6: resolved at the LLM boundary, so Phase 0 can run before a model has been chosen."""
        if not self.llm_model:
            raise ConfigError(
                "LLM_MODEL is not set. Choose one with `regthreads llm probe --model <litellm-model-id>` "
                "and record the outcome in docs/source-notes.md (Appendix A V12/V16)."
            )
        return self.llm_model

    def require_api_key(self) -> str:
        """§10: write endpoints compare against this in constant time."""
        key = self.api_key.get_secret_value()
        if not key or key in _PLACEHOLDER_API_KEYS:
            raise ConfigError("API_KEY is not set; write endpoints are disabled")
        return key


def _stringish_fields() -> frozenset[str]:
    """Field names whose annotation is ``str`` or ``SecretStr`` (including optional forms)."""
    names = set()
    for name, field in Settings.model_fields.items():
        annotation = field.annotation
        args = get_args(annotation) or (annotation,)
        if any(a in (str, SecretStr) for a in args):
            names.add(name)
    return frozenset(names)


_STRINGISH_FIELDS = _stringish_fields()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, parsed once.

    Cached so that validation runs a single time per process and every module observes the same object.
    Call :func:`reset_settings_cache` in tests that manipulate the environment.
    """
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached :class:`Settings` (tests only)."""
    get_settings.cache_clear()


def load_dotenv_into_environ(path: str | os.PathLike[str] = ".env") -> None:
    """Copy ``.env`` into ``os.environ`` for variables this application never reads itself.

    Why this exists: :class:`Settings` parses ``.env`` into *this object*, which is enough for our own
    configuration — but LiteLLM authenticates to Vertex AI by reading ``GOOGLE_APPLICATION_CREDENTIALS``
    and ``VERTEXAI_*`` from the *process environment* (§5.6). Inside Compose that happens via
    ``env_file:``; for a host-side ``uv run regthreads …`` nothing would otherwise export them.

    Existing environment variables always win, values are never inspected here, and a missing file is not
    an error. Call once from an entrypoint (CLI, API, scheduler) — never at import time.
    """
    from dotenv import load_dotenv  # a pydantic-settings dependency; no new requirement

    load_dotenv(dotenv_path=os.fspath(path), override=False)
