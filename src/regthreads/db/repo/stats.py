"""SQL for `/api/v1/stats` and a source's `SourceHealth` (§7)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from regthreads.db.models import Event, ExtractionStatus, FetchRun, PendingReference, Source, Thread, ThreadStatus


@dataclass(frozen=True)
class Counts:
    events_total: int
    events_24h: int
    threads_open: int
    pending_extraction: int
    needs_review: int
    pending_references_open: int


def counts(session: Session, now: dt.datetime) -> Counts:
    total, recent, pending, review = session.execute(
        select(
            func.count(),
            func.count().filter(Event.created_at >= now - dt.timedelta(hours=24)),
            func.count().filter(Event.extraction_status.in_((ExtractionStatus.PENDING, ExtractionStatus.RULES_DONE))),
            func.count().filter(Event.needs_review, Event.extraction_status != ExtractionStatus.REVIEWED),
        ).select_from(Event)
    ).one()
    threads = session.execute(
        select(func.count()).select_from(Thread).where(Thread.status == ThreadStatus.OPEN)
    ).scalar_one()
    open_refs = session.execute(
        select(func.count()).select_from(PendingReference).where(PendingReference.resolved_event_id.is_(None))
    ).scalar_one()
    return Counts(int(total), int(recent), int(threads), int(pending), int(review), int(open_refs))


def items_new_since(session: Session, source: Source, since: dt.datetime) -> int:
    return int(
        session.execute(
            select(func.coalesce(func.sum(FetchRun.items_new), 0)).where(
                FetchRun.source_id == source.id, FetchRun.started_at >= since
            )
        ).scalar_one()
    )


def parse_failures(session: Session) -> int:
    """Events the parse stage gave up on (§2.5: three attempts, then ``failed``) and nobody has handled."""
    return int(
        session.execute(
            select(func.count()).select_from(Event).where(
                Event.extraction_status == ExtractionStatus.FAILED, Event.review_reason == "parse_failed"
            )
        ).scalar_one()
    )


def capture_delays(session: Session, since: dt.datetime, issuers: tuple[str, ...]) -> list[float]:
    """§11.3: ``created_at - published_at`` in seconds for each event of ``issuers`` created on/after ``since``."""
    rows = session.execute(
        select(func.extract("epoch", Event.created_at - Event.published_at)).where(
            Event.issuer.in_(issuers), Event.created_at >= since
        )
    ).scalars()
    return [float(r) for r in rows]
