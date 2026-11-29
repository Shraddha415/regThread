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
        # Redact rather than pass through: the guard exists to stop a cyclic structure hanging the
        # logger, and returning the raw value would let a secret nested past the limit through unmasked
        # -- turning a safety check into a leak.
        return REDACTED
    if isinstance(value, MutableMapping):
        return {k: (REDACTED if _SECRET_KEY_RE.search(str(k)) else _redact(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, tuple) and hasattr(value, "_asdict"):
        # A namedtuple (and anything shaped like one, e.g. urllib's ParseResult) is rendered as a
        # mapping so its FIELD NAMES are visible to the key pattern -- a `password` field would
        # otherwise sail through untouched, since a tuple has no keys to match on. Rebuilding it with
        # type(value)(rebuilt) would also raise TypeError: the constructor wants N positional fields,
        # not one list, and that exception escapes the processor chain into the caller.
        return _redact(dict(value._asdict()), depth)
    if isinstance(value, (list, tuple)):
        rebuilt = [_redact(v, depth + 1) for v in value]
        return tuple(rebuilt) if isinstance(value, tuple) else rebuilt
    return value


#: A Telegram bot token travels in the *URL* (`/bot<id>:<secret>/sendMessage`), so no key name gives it away.
_TOKEN_VALUE_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}|\b\d{6,}:[A-Za-z0-9_-]{30,}")


def _scrub(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return _TOKEN_VALUE_RE.sub(REDACTED, value)
    if depth >= _MAX_DEPTH:
        return value
    if isinstance(value, MutableMapping):
        return {k: _scrub(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, depth + 1) for v in value]
    return value


def scrub_token_values(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: blank a bot token wherever it appears inside a string (messages, errors, tracebacks)."""
    return {k: _scrub(v) for k, v in event_dict.items()}


def redact_secrets(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: blank every value whose key looks like a secret (§10)."""
    return {k: (REDACTED if _SECRET_KEY_RE.search(str(k)) else _redact(v)) for k, v in event_dict.items()}


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Install the logging configuration.

    Call once from an entrypoint. ``json_output=False`` gives the human-readable console renderer, which
    is what an interactive terminal gets; everything else -- a container, a pipe, a CI log -- gets JSON,
    because that is where logs are read by machine (§NFR-6).

    Records from the standard library (uvicorn's access log, SQLAlchemy, httpx) are routed through the
    same processor chain via :class:`structlog.stdlib.ProcessorFormatter`, so a run produces **one**
    format rather than JSON interleaved with plain text.
    """
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,  # run_id / event_id bound by bind_run_context()
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),  # §13.4-10: logs are UTC
        redact_secrets,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        scrub_token_values,  # after format_exc_info, so a traceback that quotes the URL is scrubbed too
    ]
    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer()
        if json_output
        else structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    )

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
        )
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(numeric_level)
    # httpx logs every request URL at INFO, and the Telegram URL contains the bot token. Quiet at the source as well
    # as scrubbing the value: a secret that is never logged cannot be leaked by a pattern that misses it.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, numeric_level))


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
