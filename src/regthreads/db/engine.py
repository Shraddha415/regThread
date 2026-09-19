"""Engine and session factory (§9).

Usage::

    from regthreads.db.engine import session

    with session() as s:
        ...

The context manager commits on a clean exit and rolls back on an exception, so a crash mid-stage leaves
the database consistent (§NFR-5).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from regthreads.settings import get_settings


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Process-wide engine.

    ``pool_pre_ping`` matters here because the scheduler holds connections idle between ticks and a
    restarted database would otherwise hand back a dead connection on the next run.
    """
    settings = get_settings()
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        future=True,
    )


@lru_cache(maxsize=1)
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)


@contextmanager
def session() -> Iterator[Session]:
    """A transactional session: commit on success, roll back on any exception."""
    s = get_sessionmaker()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def reset_engine_cache() -> None:
    """Dispose the engine and drop the cached factories (tests, and after a settings change)."""
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
