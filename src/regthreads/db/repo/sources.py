"""SQL for the `sources` table (§3.2, §4.4).

Sync semantics, which no section of the design states outright (finding F09): **upsert by `key`, never
delete**, and `enabled` is owned by `config/sources.yaml`. Deleting rows absent from the YAML would
break the foreign keys in `fetch_runs`, `raw_documents`, `events` and `alerts`; leaving stale rows
enabled would keep fetching a source someone deliberately removed. Upsert-never-delete keeps history
intact, and a source is retired by setting `enabled: false` in the file.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import Source
from regthreads.db.repo._common import WAS_INSERTED, SyncResult

if TYPE_CHECKING:  # config_loader imports this module for sync_to_db(); avoid the cycle at runtime
    from regthreads.config_loader import SourceConfig

_SYNCED_COLUMNS = (
    "name",
    "source_type",
    "issuer",
    "fetch_kind",
    "url",
    "cadence_minutes",
    "expected_max_gap_hours",
    "retention",
    "is_fact_source",
    "enabled",
    "config",
)


def upsert_many(session: Session, configs: list[SourceConfig]) -> SyncResult:
    """Insert or update one row per config entry, keyed on `sources.key`. Never deletes."""
    if not configs:
        return SyncResult(0, 0)

    rows = [
        {
            "key": c.key,
            "name": c.name,
            "source_type": c.source_type,
            "issuer": c.issuer,
            "fetch_kind": c.fetch_kind,
            "url": c.url,
            "cadence_minutes": c.cadence_minutes,
            "expected_max_gap_hours": c.expected_max_gap_hours,
            "retention": c.retention,
            "is_fact_source": c.is_fact_source,
            "enabled": c.enabled,
            "config": c.config,
        }
        for c in configs
    ]
    stmt = insert(Source).values(rows)
    # `robots_allowed` is deliberately not in _SYNCED_COLUMNS: it is discovered at fetch time, not
    # declared in YAML, so a sync must not clear it.
    stmt = stmt.on_conflict_do_update(
        index_elements=[Source.key],
        set_={col: stmt.excluded[col] for col in _SYNCED_COLUMNS}
        | {"updated_at": dt.datetime.now(dt.UTC)},
    )
    flags = session.execute(stmt.returning(WAS_INSERTED)).scalars().all()
    inserted = sum(1 for f in flags if f)
    return SyncResult(inserted=inserted, updated=len(flags) - inserted)


def get_by_key(session: Session, key: str) -> Source | None:
    return session.execute(select(Source).where(Source.key == key)).scalar_one_or_none()


def list_all(session: Session) -> list[Source]:
    return list(session.execute(select(Source).order_by(Source.key)).scalars())


def list_enabled(session: Session) -> list[Source]:
    return list(session.execute(select(Source).where(Source.enabled).order_by(Source.key)).scalars())
