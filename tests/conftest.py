"""Shared fixtures.

Unit tests never touch the network or a database (§13.4-9). Integration tests need PostgreSQL and are
skipped — not failed — when it is not reachable, so `pytest -q` is useful on a laptop with nothing
running while CI still enforces them via its `services:` block.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


def _upgrade_to_head() -> None:
    """The test database may predate a migration (Phase 3 adds 0002); bring it to head, idempotently."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    """An engine against the migrated database, or a skip when PostgreSQL is not available."""
    from regthreads.settings import Settings

    url = Settings(_env_file=None).database_url  # type: ignore[call-arg]
    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("select 1"))
    except Exception as exc:  # pragma: no cover - environment dependent
        engine.dispose()
        pytest.skip(f"PostgreSQL not reachable at {url.rsplit('@', 1)[-1]}: {type(exc).__name__}")
    _upgrade_to_head()
    yield engine
    engine.dispose()
