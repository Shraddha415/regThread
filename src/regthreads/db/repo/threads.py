"""Read queries over `threads` and `thread_members` for the UI (§6.6, §7)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from regthreads.db.models import Event, EventLink, Thread, ThreadMember


def get(session: Session, thread_id: uuid.UUID) -> Thread | None:
    return session.get(Thread, thread_id)


def by_ids(session: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Thread]:
    if not ids:
        return {}
    return {t.id: t for t in session.execute(select(Thread).where(Thread.id.in_(ids))).scalars()}


def members(session: Session, thread_id: uuid.UUID) -> list[tuple[ThreadMember, Event, EventLink | None]]:
    """A thread's timeline, oldest first, each member with the edge that attached it."""
    stmt = (
        select(ThreadMember, Event, EventLink)
        .join(Event, ThreadMember.event_id == Event.id)
        .outerjoin(EventLink, ThreadMember.attached_via_link_id == EventLink.id)
        .where(ThreadMember.thread_id == thread_id)
        .order_by(Event.published_at, Event.id)
    )
    return [(m, e, link) for m, e, link in session.execute(stmt).all()]
