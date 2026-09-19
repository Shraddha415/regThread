"""SQL for the `entity_types` table (§3.2, §4.6, §4.7)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import EntityType
from regthreads.db.repo._common import WAS_INSERTED, SyncResult

if TYPE_CHECKING:  # config_loader imports this module for sync_to_db(); avoid the cycle at runtime
    from regthreads.config_loader import EntityTypeConfig


def upsert_many(session: Session, configs: list[EntityTypeConfig]) -> SyncResult:
    """Upsert the applies-to vocabulary in two passes.

    `entity_types.parent_code` is a self-referencing foreign key, so a child inserted before its parent
    violates it. Rather than topologically sorting the YAML (which would make the file's order load
    bearing), every row goes in with `parent_code = NULL` first and the parents are set in a second
    statement. `config_loader` has already proved the graph resolves and is acyclic.
    """
    if not configs:
        return SyncResult(0, 0)

    rows = [
        {"code": c.code, "label": c.label, "regulator": c.regulator, "aliases": c.aliases}
        for c in configs
    ]
    stmt = insert(EntityType).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[EntityType.code],
        set_={col: stmt.excluded[col] for col in ("label", "regulator", "aliases")},
    )
    flags = session.execute(stmt.returning(WAS_INSERTED)).scalars().all()
    inserted = sum(1 for f in flags if f)

    for config in configs:
        session.execute(
            update(EntityType).where(EntityType.code == config.code).values(parent_code=config.parent_code)
        )

    return SyncResult(inserted=inserted, updated=len(flags) - inserted)


def list_all(session: Session) -> list[EntityType]:
    return list(session.execute(select(EntityType).order_by(EntityType.code)).scalars())


def codes(session: Session) -> set[str]:
    return set(session.execute(select(EntityType.code)).scalars())
