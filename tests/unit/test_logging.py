"""§10: the structlog processor must blank anything that looks like a secret, by key name."""

from __future__ import annotations

import pytest

from regthreads.logging import REDACTED, redact_secrets


def run(event: dict[str, object]) -> dict[str, object]:
    return dict(redact_secrets(None, "info", event))


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "API_KEY",
        "ApiKey",
        "telegram_bot_token",
        "TOKEN",
        "smtp_password",
        "passwd",
        "google_application_credentials",
        "CREDENTIALS",
        "authorization",
        "database_url",
        "dsn",
        "client_secret",
    ],
)
def test_secret_keys_are_blanked(key: str) -> None:
    assert run({key: "sensitive"})[key] == REDACTED


@pytest.mark.parametrize("key", ["event", "source_key_count", "url", "issuer", "monkey"])
def test_ordinary_keys_survive(key: str) -> None:
    """'source_key_count' and 'monkey' contain 'key' as a substring and must still be redacted —
    the §10 pattern is deliberately a substring match, so this documents the accepted false positives."""
    result = run({key: "value"})
    expected = REDACTED if "key" in key.lower() else "value"
    assert result[key] == expected


def test_nested_dicts_are_walked() -> None:
    out = run({"config": {"headers": {"authorization": "Bearer x"}, "timeout": 30}})
    cfg = out["config"]
    assert isinstance(cfg, dict)
    assert cfg["headers"]["authorization"] == REDACTED
    assert cfg["timeout"] == 30


def test_lists_of_dicts_are_walked() -> None:
    out = run({"sources": [{"key": "rbi", "password": "p"}, {"name": "sebi"}]})
    sources = out["sources"]
    assert isinstance(sources, list)
    assert sources[0]["password"] == REDACTED
    assert sources[1]["name"] == "sebi"


def test_cyclic_structures_terminate() -> None:
    """The logger is the one component that must never be the thing that hangs."""
    node: dict[str, object] = {"name": "loop"}
    node["self"] = node
    run({"node": node})  # must return rather than recurse forever


# =========================================================================== one format for everything
def test_application_and_stdlib_records_share_the_json_format(capsys: pytest.CaptureFixture[str]) -> None:
    """§NFR-6: a run must produce one machine-readable format, not JSON interleaved with plain text.

    uvicorn's access log, SQLAlchemy and httpx all log through the standard library; before
    ProcessorFormatter was wired up they bypassed the renderer entirely.
    """
    import json
    import logging as stdlib_logging

    from regthreads.logging import bind_run_context, clear_run_context, configure_logging, get_logger

    try:
        configure_logging("INFO", json_output=True)
        bind_run_context(run_id="r-42")
        get_logger("app").info("ours", api_key="shh", n=1)
        stdlib_logging.getLogger("uvicorn.access").info("127.0.0.1 - GET /health 200")
        lines = [ln for ln in capsys.readouterr().err.splitlines() if ln.strip()]

        assert len(lines) == 2
        ours, foreign = (json.loads(ln) for ln in lines)
        assert ours["event"] == "ours"
        assert ours["api_key"] == REDACTED
        assert ours["run_id"] == "r-42"
        # The stdlib record picks up the same timestamp, level and bound context.
        assert foreign["event"] == "127.0.0.1 - GET /health 200"
        assert foreign["run_id"] == "r-42"
        assert foreign["level"] == "info"
        assert "timestamp" in foreign
    finally:
        clear_run_context()
        configure_logging("INFO", json_output=False)


def test_console_mode_still_redacts(capsys: pytest.CaptureFixture[str]) -> None:
    from regthreads.logging import configure_logging, get_logger

    configure_logging("INFO", json_output=False)
    get_logger("app").info("ours", token="hunter2")
    err = capsys.readouterr().err
    assert "hunter2" not in err
    assert REDACTED in err
