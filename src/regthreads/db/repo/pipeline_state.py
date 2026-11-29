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
#: §11.4 "thread_reviews": which multi-issuer threads a person has confirmed, ``{thread_id: confirmed_at}``. Kept
#: here instead of in a table of its own (D-156): it is a handful of rows that only the backtest reads.
THREAD_REVIEWS_KEY = "thread.reviews"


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


def confirm_thread(session: Session, thread_id: str, now: dt.datetime | None = None) -> bool:
    """Record that a person confirmed a thread. ``True`` if it was not confirmed before."""
    state = get(session, THREAD_REVIEWS_KEY) or {}
    if thread_id in state:
        return False
    set_(session, THREAD_REVIEWS_KEY, {**state, thread_id: (now or dt.datetime.now(dt.UTC)).isoformat()})
    return True


def confirmed_threads(session: Session) -> dict[str, str]:
    return dict(get(session, THREAD_REVIEWS_KEY) or {})


def get_updated_at(session: Session, key: str) -> dt.datetime | None:
    """When ``key`` was last written, or ``None`` if it never was."""
    return session.execute(
        select(PipelineState.updated_at).where(PipelineState.key == key)
    ).scalar_one_or_none()


RUN_REQUESTS_KEY = "source.run_requests"


def queue_source_run(session: Session, source_key: str, *, now: dt.datetime | None = None) -> str:
    """`POST /sources/{key}/run` (§7): record the request in ``pipeline_state``; the scheduler picks it up within 60 s.
    Returns the request id. A repeat request for a source already queued reuses the queued one."""
    import uuid

    state = get(session, RUN_REQUESTS_KEY) or {"requests": []}
    for request in state["requests"]:
        if request["key"] == source_key:
            return str(request["id"])
    request_id = str(uuid.uuid4())
    stamp = (now or dt.datetime.now(dt.UTC)).isoformat()
    state["requests"].append({"id": request_id, "key": source_key, "at": stamp})
    set_(session, RUN_REQUESTS_KEY, state)
    return request_id


def take_source_runs(session: Session) -> list[dict[str, Any]]:
    """The queued requests, emptying the queue (the scheduler's 60-second poll)."""
    state = get(session, RUN_REQUESTS_KEY) or {"requests": []}
    if state["requests"]:
        set_(session, RUN_REQUESTS_KEY, {"requests": []})
    return list(state["requests"])
