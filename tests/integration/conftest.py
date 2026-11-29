"""Integration fixtures for Phase 1: a clean, synced database and a session factory."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from regthreads.config_loader import load_config, sync_to_db

#: Tables the pipeline writes. Truncating `sources` cascades to everything that references it.
_STATE_KEYS = ("features", "link.watermark", "embed.watermark", "pipeline.tick", "source.run_requests", "thread.reviews")


def _wipe(engine: Engine) -> None:
    with Session(bind=engine) as s:
        for table in ("sources", "companies", "entity_types", "digests", "gold_items", "alerts", "llm_calls", "llm_batches"):
            s.execute(text(f"truncate table {table} restart identity cascade"))
        s.execute(
            text("delete from pipeline_state where key = any(:keys) or key like 'digest.%'"), {"keys": list(_STATE_KEYS)}
        )
        s.commit()


@pytest.fixture
def clean_db(db_engine: Engine) -> Iterator[Engine]:
    """An empty pipeline database. Truncated before *and* after, so a failing test cannot poison the next."""
    _wipe(db_engine)
    try:
        yield db_engine
    finally:
        _wipe(db_engine)


@pytest.fixture
def synced_db(clean_db: Engine, repo_root: Path) -> Engine:
    """`clean_db` plus the shipped sources, companies and entity types (`regthreads sources sync`)."""
    with Session(bind=clean_db) as s:
        sync_to_db(s, load_config(repo_root / "config"))
        s.commit()
    return clean_db


SessionFactory = Callable[[], AbstractContextManager[Session]]


@pytest.fixture
def factory(clean_db: Engine) -> SessionFactory:
    """Same contract as `regthreads.db.engine.session`: commit on success, roll back on error."""

    @contextmanager
    def make() -> Iterator[Session]:
        s = Session(bind=clean_db, expire_on_commit=False)
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    return make
