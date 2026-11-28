"""SQL for the `entity_types` table (§3.2, §4.6, §4.7)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, true, update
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


def trigram_code(session: Session, phrase: str, minimum: float = 0.85) -> str | None:
    """§5.3 step 4: the entity whose alias is most `pg_trgm`-similar to ``phrase``, if ≥ ``minimum``.

    Lives here, not in `extract/rules`, because the rules are pure and SQL belongs to the repo layer
    (findings F052/F054); the runner hands this to `applies_to` as a callback.
    """
    aliases = func.unnest(EntityType.aliases).table_valued("alias").render_derived()
    similarity = func.similarity(aliases.c.alias, phrase)
    row = session.execute(
        select(EntityType.code)
        .select_from(EntityType)
        .join(aliases, true())
        .where(similarity >= minimum)
        .order_by(similarity.desc())
        .limit(1)
    ).first()
    return str(row[0]) if row else None
