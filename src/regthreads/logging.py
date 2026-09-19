"""structlog configuration: JSON lines, with secret redaction (BLUEPRINT §9, §10).

§10 requires that the GCP service-account path, any provider API key, the SMTP password, the Telegram
token, ``API_KEY`` and ``DATABASE_URL`` never appear in a log line. Two mechanisms cover that:

* ``settings.py`` wraps secret-bearing values in :class:`~pydantic.SecretStr`, whose ``repr`` is already
  ``**********``;
* :func:`redact_secrets` below, a structlog processor that blanks any *key* matching
  ``*KEY*|*TOKEN*|*PASSWORD*|*CREDENTIALS*``, recursively, whatever its value.

The second exists because the first only protects values that happen to travel as ``SecretStr``. A dict
splatted into a log call — ``log.info("config", **row)`` — is caught by the key name alone.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars, unbind_contextvars

__all__ = [
    "bind_run_context",
    "clear_run_context",
    "configure_logging",
    "get_logger",
    "redact_secrets",
]

REDACTED = "***redacted***"

# §10, verbatim: *KEY*|*TOKEN*|*PASSWORD*|*CREDENTIALS*. DATABASE_URL and DSNs are added because a
# libpq URL carries its password inline, which no key-name pattern in §10 would otherwise catch.
_SECRET_KEY_RE = re.compile(
    r"(key|token|password|passwd|secret|credential|credentials|authorization|database_url|dsn)",
    re.IGNORECASE,
)

# Depth guard: log payloads are shallow by construction, and an unbounded walk over a cyclic structure
# would hang the logger — the one place in the system that must never be the thing that fails.
_MAX_DEPTH = 6


def _redact(value: Any, depth: int = 0) -> Any:
    if depth >= _MAX_DEPTH:
        return value
    if isinstance(value, MutableMapping):
        return {k: (REDACTED if _SECRET_KEY_RE.search(str(k)) else _redact(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        rebuilt = [_redact(v, depth + 1) for v in value]
        return type(value)(rebuilt) if isinstance(value, tuple) else rebuilt
    return value


def redact_secrets(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: blank every value whose key looks like a secret (§10)."""
    return {k: (REDACTED if _SECRET_KEY_RE.search(str(k)) else _redact(v)) for k, v in event_dict.items()}


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Install the JSON-lines logging configuration.

    Call once from an entrypoint. ``json_output=False`` gives the human-readable console renderer, which
    is what the CLI uses interactively; the containers keep JSON so logs stay machine-readable (§NFR-6).
    """
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,  # run_id / event_id bound by bind_run_context()
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),  # §13.4-10: logs are UTC
        redact_secrets,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if json_output:
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty()))

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    # Route stdlib logging (uvicorn, sqlalchemy, httpx) through the same handler and level.
    logging.basicConfig(format="%(message)s", stream=sys.stderr, level=numeric_level, force=True)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """A bound logger. Use the module name, e.g. ``get_logger(__name__)``."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger


def bind_run_context(**kwargs: Any) -> None:
    """Bind correlation ids (``run_id``, ``event_id``, ``source_key``) for the current task (§NFR-6)."""
    bind_contextvars(**kwargs)


def clear_run_context(*keys: str) -> None:
    """Unbind the named correlation ids, or all of them when called with no arguments."""
    if keys:
        unbind_contextvars(*keys)
    else:
        clear_contextvars()
