"""CLI surface: the messages an operator actually sees when something is not configured.

These are the first commands run against a fresh checkout, so a confusing failure here is expensive.
No network, no database: every case exercised below fails (or succeeds) before either is touched.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from regthreads.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def outside_the_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run from an empty directory so the developer's own .env cannot change a result."""
    monkeypatch.chdir(tmp_path)
    yield


def test_version_prints_the_package_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "0.1.0"


def test_bare_invocation_shows_help_rather_than_failing() -> None:
    """Typer's no_args_is_help exits 2; what matters is that it explains itself, not that it succeeds."""
    result = runner.invoke(app, [])
    assert "regulatory-change monitor" in result.output
    assert "sources" in result.output


@pytest.mark.parametrize("args", [["db", "--help"], ["sources", "--help"], ["llm", "--help"], ["--help"]])
def test_help_works_for_every_group(args: list[str]) -> None:
    """A broken .env used to take these down too; help must never need configuration."""
    assert runner.invoke(app, args).exit_code == 0


def test_llm_probe_without_a_model_points_at_the_probe() -> None:
    result = runner.invoke(app, ["llm", "probe"])
    assert result.exit_code == 2
    assert "LLM_MODEL is not set" in result.output
    assert "llm probe --model" in result.output


def test_sources_probe_without_a_contact_email_refuses() -> None:
    """§NFR-4: no request goes out without a reachable contact address."""
    result = runner.invoke(app, ["sources", "probe", "--all"])
    assert result.exit_code == 2
    assert "CONTACT_EMAIL" in result.output


def test_sources_probe_requires_a_key_or_all() -> None:
    result = runner.invoke(app, ["sources", "probe"])
    assert result.exit_code != 0
    assert "source key" in result.output or "--all" in result.output


def test_sources_sync_check_validates_without_touching_the_database(repo_root: Path) -> None:
    """--check is the one way to validate config/*.yaml before postgres is even up."""
    result = runner.invoke(app, ["sources", "sync", "--check"], env={"PWD": str(repo_root)})
    assert result.exit_code == 0
    assert "config ok" in result.stdout
    assert "21 sources" in result.stdout


def test_an_unparseable_env_file_names_itself(tmp_path: Path) -> None:
    """A pydantic traceback from the callback used to kill every sub-command with no mention of .env."""
    (tmp_path / ".env").write_text("API_PORT=not-a-number\n")
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 2
    assert "invalid configuration" in result.output
    assert ".env" in result.output


def test_a_blank_optional_setting_does_not_break_the_cli(tmp_path: Path) -> None:
    """`SMTP_PORT=` is a plausible thing to write for an optional Phase 4 setting."""
    (tmp_path / ".env").write_text("SMTP_PORT=\nTELEGRAM_BOT_TOKEN=\nLLM_PRICE_INPUT_PER_MTOK=\n")
    assert runner.invoke(app, ["version"]).exit_code == 0


def test_an_unknown_source_key_is_reported(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("CONTACT_EMAIL=ops@regthreads.test\n")
    result = runner.invoke(app, ["sources", "probe", "not_a_source"])
    assert result.exit_code != 0
    assert "not_a_source" in result.output


# =========================================================================== provider credentials
def test_llm_probe_names_the_missing_gemini_key(tmp_path: Path) -> None:
    """A missing credential should be reported by name, not relayed as a provider 401."""
    (tmp_path / ".env").write_text("LLM_MODEL=gemini/gemini-2.5-flash\n")
    result = runner.invoke(app, ["llm", "probe"])
    assert result.exit_code == 2
    assert "GEMINI_API_KEY is not set" in result.output
    assert "aistudio.google.com" in result.output


def test_llm_probe_names_the_missing_vertex_credential(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "LLM_MODEL=vertex_ai/gemini-2.5-flash\nVERTEXAI_PROJECT=p\nVERTEXAI_LOCATION=us-east5\n"
    )
    result = runner.invoke(app, ["llm", "probe"])
    assert result.exit_code == 2
    assert "GOOGLE_APPLICATION_CREDENTIALS is not set" in result.output
