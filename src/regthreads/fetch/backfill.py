"""`regthreads backfill <source_key>`: pull a source's history in through the ordinary driver (§12 Phase 5).

Off unless the `backfill` switch is on. The driver does the work, so deduplication, retention, the breaker and
politeness are exactly the live path's; a repeat backfill creates nothing new. Never run as part of the build.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.engine import session as default_session
from regthreads.db.repo import sources as sources_repo
from regthreads.fetch import driver
from regthreads.fetch.archive import RbiCircularIndexArchiveAdapter
from regthreads.fetch.http import PoliteClient
from regthreads.logging import get_logger

log = get_logger(__name__)

ARCHIVE_SOURCES = {"rbi_circular_index"}


class BackfillRefused(RuntimeError):
    """The switch is off, or the source cannot be backfilled; the message says what to do."""


def run(
    key: str,
    *,
    client: PoliteClient,
    data_dir: Path,
    years: list[int] | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = default_session,
) -> driver.FetchReport:
    with session_factory() as s:
        if not features.is_enabled(s, "backfill"):
            raise BackfillRefused("the 'backfill' switch is off: `regthreads features enable backfill` first")
        source = sources_repo.get_by_key(s, key)
        if source is None:
            raise BackfillRefused(f"no source named {key!r}; run `regthreads sources sync` first")
        if not source.enabled:
            raise BackfillRefused(f"{key} is disabled in config/sources.yaml and is not backfilled")
        if years and key not in ARCHIVE_SOURCES:
            raise BackfillRefused(
                f"{key} has no verified archive to walk (docs/source-notes.md); backfilling it is a normal fetch of "
                "the listing it serves, so run without --years"
            )
        adapter = RbiCircularIndexArchiveAdapter(years) if years else None
        return driver.run(s, source, client, data_dir=data_dir, adapter=adapter)
