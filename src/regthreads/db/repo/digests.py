"""SQL for `digests` (§8.1) and the reads the digest is built from."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import Digest, Event, ExtractionStatus, Thread, ThreadMember
from regthreads.db.repo import pipeline_state

_DONE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)


def latest(session: Session) -> Digest | None:
    return session.execute(select(Digest).order_by(Digest.digest_date.desc()).limit(1)).scalar_one_or_none()


def previous_window_end(session: Session) -> dt.datetime | None:
    """§8.1: the window starts where the previous digest's window ended."""
    return session.execute(select(func.max(Digest.window_end))).scalar_one_or_none()


def by_date(session: Session, day: dt.date) -> Digest | None:
    return session.execute(select(Digest).where(Digest.digest_date == day)).scalar_one_or_none()


def list_all(session: Session, limit: int = 365) -> list[Digest]:
    return list(session.execute(select(Digest).order_by(Digest.digest_date.desc()).limit(limit)).scalars())


def insert_once(
    session: Session,
    *,
    day: dt.date,
    window_start: dt.datetime,
    window_end: dt.datetime,
    content_md: str,
    content_html: str,
    event_count: int,
) -> Digest | None:
    """``digest_date`` is UNIQUE: a second insert for the same IST day does nothing and returns ``None``."""
    created = session.execute(
        insert(Digest)
        .values(
            digest_date=day,
            window_start=window_start,
            window_end=window_end,
            content_md=content_md,
            content_html=content_html,
            event_count=event_count,
        )
        .on_conflict_do_nothing(index_elements=[Digest.digest_date])
        .returning(Digest.id)
    ).scalar_one_or_none()
    return session.get(Digest, created) if created is not None else None


def mark_sent(session: Session, digest: Digest, channel: str, when: dt.datetime) -> None:
    if channel == "email":
        digest.sent_email_at = when
    else:
        digest.sent_telegram_at = when
    session.flush()


INCLUDED_KEY = "digest.included"
INCLUDED_KEEP_DAYS = 30


def events_for_digest(
    session: Session, since: dt.datetime, end: dt.datetime, exclude: Collection[uuid.UUID] = ()
) -> list[Event]:
    """Extracted events that arrived in ``[since, end)`` and no earlier digest has shown, oldest first."""
    stmt = select(Event).where(Event.extraction_status.in_(_DONE), Event.created_at >= since, Event.created_at < end)
    if exclude:
        stmt = stmt.where(Event.id.not_in(list(exclude)))
    return list(session.execute(stmt.order_by(Event.published_at, Event.id)).scalars())


def included_ids(session: Session) -> set[uuid.UUID]:
    """Events an earlier digest has shown. Kept in ``pipeline_state`` (D-162), not on the events: writing an event
    would move ``updated_at`` and make every link and embed stage look at it again."""
    return {uuid.UUID(k) for k in (pipeline_state.get(session, INCLUDED_KEY) or {})}


def mark_included(session: Session, ids: Collection[uuid.UUID], day: dt.date) -> None:
    """Record ``ids`` as shown on ``day``; entries older than 30 days are dropped (the catch-up window is 3)."""
    keep_from = (day - dt.timedelta(days=INCLUDED_KEEP_DAYS)).isoformat()
    state = {k: v for k, v in (pipeline_state.get(session, INCLUDED_KEY) or {}).items() if v >= keep_from}
    state.update({str(i): day.isoformat() for i in ids})
    pipeline_state.set_(session, INCLUDED_KEY, state)


def threads_by_ids(session: Session, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Thread]:
    if not ids:
        return {}
    return {t.id: t for t in session.execute(select(Thread).where(Thread.id.in_(list(ids)))).scalars()}


def member_roles(session: Session, event_ids: Collection[uuid.UUID]) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    """``(thread_id, event_id) -> role value`` for the given events."""
    if not event_ids:
        return {}
    rows = session.execute(
        select(ThreadMember.thread_id, ThreadMember.event_id, ThreadMember.role).where(
            ThreadMember.event_id.in_(list(event_ids))
        )
    ).all()
    return {(t, e): r.value for t, e, r in rows}


def upcoming_threads(session: Session, start: dt.date, end: dt.date) -> list[Thread]:
    """Threads whose *current* effective date falls in ``[start, end]`` (§8.1 "Effective in the next 30 days")."""
    return list(
        session.execute(
            select(Thread)
            .where(Thread.current_effective_date.between(start, end))
            .order_by(Thread.current_effective_date, Thread.id)
        ).scalars()
    )
