"""Read queries over `events` for the UI (§7).

Only reads live here so far: the write side (`insert_stub`, `rekey_dedup`) arrives with the fetch
driver in Phase 1.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, false, func, literal, not_, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from regthreads.db.models import EffectiveDateKind, Event, ExtractionStatus, Thread, Vertical


@dataclass(frozen=True)
class EventFilter:
    """What the reader asked to see. Empty tuples mean "no restriction"."""

    verticals: tuple[str, ...] = ()
    issuers: tuple[str, ...] = ()
    change_types: tuple[str, ...] = ()
    #: One entry per entity type the reader holds: ``(code, codes that address it)``. The second
    #: element is the code itself plus its ancestors (§4.7: `SCB` addresses a payments bank).
    applies: tuple[tuple[str, tuple[str, ...]], ...] = ()
    q: str = ""
    #: Entity codes whose name matches ``q``, so "NBFC" finds what is addressed to NBFCs.
    q_codes: tuple[str, ...] = ()
    needs_review: bool = False


def _conditions(f: EventFilter) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = []
    if f.verticals:
        conds.append(Event.verticals.overlap([Vertical(v) for v in f.verticals]))
    elif not (f.q or f.issuers or f.needs_review):
        # FR-4: `other` is stored and searchable but stays out of the default view. Asking for an
        # issuer or the review queue is a specific enough request to lift that.
        conds.append(Event.verticals.overlap([Vertical.PAYMENTS, Vertical.LENDING]))
    if f.issuers:
        conds.append(Event.issuer.in_(f.issuers))
    if f.change_types:
        conds.append(Event.change_type.in_(f.change_types))
    if f.applies:
        # §4.7: addressed to the reader when a code that covers them is listed and they are not
        # carved out by a parenthetical exclusion.
        conds.append(
            or_(
                *(
                    and_(
                        Event.applies_to.overlap(list(covering)),
                        not_(Event.applies_to_exclusions.contains([code])),
                    )
                    for code, covering in f.applies
                )
            )
        )
    if f.needs_review:
        conds.append(Event.needs_review.is_(True))
    if f.q:
        # ponytail: keyword search only, newest first. Phase 3 adds the vector half and RRF ranking.
        conds.append(
            or_(
                Event.search_tsv.bool_op("@@")(func.websearch_to_tsquery("english", f.q)),
                Event.reference_number.icontains(f.q, autoescape=True),
                Event.applies_to.overlap(list(f.q_codes)) if f.q_codes else false(),
            )
        )
    return conds


def list_recent(
    session: Session,
    f: EventFilter,
    *,
    before: tuple[dt.datetime, uuid.UUID] | None = None,
    limit: int = 30,
) -> list[Event]:
    """Newest first, cursor-paginated on ``(published_at, id)`` (§7) so inserts never shift a page."""
    stmt = select(Event).where(*_conditions(f))
    if before is not None:
        stmt = stmt.where(tuple_(Event.published_at, Event.id) < tuple_(literal(before[0]), literal(before[1])))
    stmt = stmt.order_by(Event.published_at.desc(), Event.id.desc()).limit(limit)
    return list(session.execute(stmt).scalars())


def deadlines(
    session: Session, f: EventFilter, *, start: dt.date, end: dt.date
) -> list[tuple[Event, Thread | None, dt.date | None]]:
    """Fact events whose effective date falls in ``[start, end]``, soonest first.

    For an event in a thread only the member that sets the thread's *current* date is returned, so an
    extended deadline appears once, at its new date. The third element is the thread root's own
    effective date, which differs from the event's when the deadline has moved (§6.6).
    """
    root = aliased(Event)
    stmt = (
        select(Event, Thread, root.effective_date)
        .outerjoin(Thread, Event.thread_id == Thread.id)
        .outerjoin(root, Thread.root_event_id == root.id)
        .where(
            Event.is_fact_source,
            Event.effective_date.between(start, end),
            or_(Event.thread_id.is_(None), Thread.current_effective_date_source_event_id == Event.id),
            *_conditions(f),
        )
        .order_by(Event.effective_date, Event.published_at.desc())
    )
    return [(e, t, d) for e, t, d in session.execute(stmt).all()]


def undated(session: Session, f: EventFilter, *, limit: int = 10) -> list[Event]:
    """Obligations whose start date could not be established and that a person must check (§5.2 rule 7).

    These have no place on a calendar, which is exactly why they need their own: an undated
    obligation that only appears in the change log is the one most likely to be missed.
    """
    stmt = (
        select(Event)
        .where(
            Event.is_fact_source,
            Event.needs_review,
            Event.effective_date.is_(None),
            Event.effective_date_kind == EffectiveDateKind.UNKNOWN,
            *_conditions(f),
        )
        .order_by(Event.published_at.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def get(session: Session, event_id: uuid.UUID) -> Event | None:
    return session.get(Event, event_id)


def by_ids(session: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Event]:
    if not ids:
        return {}
    return {e.id: e for e in session.execute(select(Event).where(Event.id.in_(ids))).scalars()}


def issuers(session: Session) -> list[str]:
    """Distinct issuers of fact-source events, for the filter options."""
    stmt = select(Event.issuer).where(Event.is_fact_source).distinct().order_by(Event.issuer)
    return list(session.execute(stmt).scalars())


@dataclass(frozen=True)
class Backlog:
    total: int
    awaiting_summary: int
    needs_review: int


def backlog(session: Session) -> Backlog:
    """How much of the archive is not finished: no summary yet, or flagged for a person."""
    waiting = (ExtractionStatus.PENDING, ExtractionStatus.RULES_DONE)
    total, awaiting, review = session.execute(
        select(
            func.count(),
            func.count().filter(Event.extraction_status.in_(waiting)),
            func.count().filter(Event.needs_review),
        ).select_from(Event)
    ).one()
    return Backlog(total=total, awaiting_summary=awaiting, needs_review=review)
