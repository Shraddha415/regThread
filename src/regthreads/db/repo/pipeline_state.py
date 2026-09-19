"""`pipeline_state` — watermarks for the incremental stages (§2.2).

Keys in use:

===================  ==========================================================
``pipeline.tick``    last completed `pipeline tick`; read by ``/health`` (§7)
``link.watermark``   ``events.updated_at`` high-water mark for the link stage
``embed.watermark``  same, for the embed stage
===================  ==========================================================

§2.2 names only the two watermarks. ``pipeline.tick`` is added here because §7's ``/health`` reports
``last_pipeline_tick`` and no section said where it comes from — see `decision.md` D-028.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import PipelineState

TICK_KEY = "pipeline.tick"
LINK_WATERMARK_KEY = "link.watermark"
EMBED_WATERMARK_KEY = "embed.watermark"


def get(session: Session, key: str) -> dict[str, Any] | None:
    """The stored value for ``key``, or ``None`` if the stage has never run."""
    return session.execute(select(PipelineState.value).where(PipelineState.key == key)).scalar_one_or_none()


def set_(session: Session, key: str, value: dict[str, Any]) -> None:
    """Upsert ``key``. Idempotent: running a stage twice overwrites, never duplicates (§13.4-8)."""
    stmt = insert(PipelineState).values(key=key, value=value, updated_at=dt.datetime.now(dt.UTC))
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[PipelineState.key],
            set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at},
        )
    )


def get_updated_at(session: Session, key: str) -> dt.datetime | None:
    """When ``key`` was last written, or ``None`` if it never was."""
    return session.execute(
        select(PipelineState.updated_at).where(PipelineState.key == key)
    ).scalar_one_or_none()
