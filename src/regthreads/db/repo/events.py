"""Read queries over `events` for the UI (§7).

Reads only. The write side lives with the stage that owns it: the fetch stub in `repo/fetch.py`, the
rules result and the re-key in `repo/extraction.py`. The second half of this module is the JSON API's
query set (§7).
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, false, func, literal, not_, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from regthreads.db.models import (
    Company,
    EffectiveDateKind,
    Event,
    EventCompany,
    EventEmbedding,
    EventLink,
    ExtractionStatus,
    RawDocument,
    RetentionPolicy,
    Source,
    Thread,
    Vertical,
)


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
    #: Events the vector half of a hybrid search found (§7); empty when no embeddings exist.
    q_ids: tuple[uuid.UUID, ...] = ()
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
                Event.id.in_(f.q_ids) if f.q_ids else false(),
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


# ===========================================================================  JSON API (§7)
@dataclass(frozen=True)
class ApiFilter:
    """`GET /api/v1/events` filters. Unlike :class:`EventFilter` there is no default view: the API returns
    what was asked for, `other` included."""

    since: dt.datetime | None = None  # inclusive, UTC instant (the IST day start, see ist.py)
    until: dt.datetime | None = None  # exclusive, UTC instant (the IST day end)
    issuers: tuple[str, ...] = ()
    source_types: tuple[str, ...] = ()
    verticals: tuple[str, ...] = ()
    change_types: tuple[str, ...] = ()
    doc_kinds: tuple[str, ...] = ()
    #: One entry per requested code: the code plus its ancestors (§4.7), as in :class:`EventFilter`.
    applies: tuple[tuple[str, tuple[str, ...]], ...] = ()
    thread_id: uuid.UUID | None = None
    min_relevance: float = 0.0
    effective_from: dt.date | None = None
    effective_to: dt.date | None = None
    needs_review: bool | None = None
    q: str = ""


def _api_conditions(f: ApiFilter) -> list[ColumnElement[bool]]:
    c: list[ColumnElement[bool]] = []
    if f.since is not None:
        c.append(Event.published_at >= f.since)
    if f.until is not None:
        c.append(Event.published_at < f.until)
    if f.issuers:
        c.append(Event.issuer.in_(f.issuers))
    if f.source_types:
        c.append(Event.source_type.in_(f.source_types))
    if f.verticals:
        c.append(Event.verticals.overlap([Vertical(v) for v in f.verticals]))
    if f.change_types:
        c.append(Event.change_type.in_(f.change_types))
    if f.doc_kinds:
        c.append(Event.doc_kind.in_(f.doc_kinds))
    if f.applies:
        c.append(
            or_(
                *(
                    and_(Event.applies_to.overlap(list(cover)), not_(Event.applies_to_exclusions.contains([code])))
                    for code, cover in f.applies
                )
            )
        )
    if f.thread_id is not None:
        c.append(Event.thread_id == f.thread_id)
    if f.min_relevance > 0:
        c.append(Event.relevance_score >= f.min_relevance)
    if f.effective_from is not None:
        c.append(Event.effective_date >= f.effective_from)
    if f.effective_to is not None:
        c.append(Event.effective_date <= f.effective_to)
    if f.needs_review is not None:
        c.append(Event.needs_review.is_(f.needs_review))
    if f.q:
        # F037: on /events `q` is a plain full-text filter that keeps the date order and the date cursor.
        c.append(
            or_(
                Event.search_tsv.bool_op("@@")(func.websearch_to_tsquery("english", f.q)),
                Event.reference_number.icontains(f.q, autoescape=True),
            )
        )
    return c


def api_list(
    session: Session, f: ApiFilter, *, before: tuple[dt.datetime, uuid.UUID] | None, limit: int
) -> list[Event]:
    """Cursor-paginated on ``(published_at DESC, id DESC)`` (§7, F040)."""
    stmt = select(Event).where(*_api_conditions(f))
    if before is not None:
        stmt = stmt.where(tuple_(Event.published_at, Event.id) < tuple_(literal(before[0]), literal(before[1])))
    return list(session.execute(stmt.order_by(Event.published_at.desc(), Event.id.desc()).limit(limit)).scalars())


def api_search(
    session: Session,
    q: str,
    *,
    since: dt.datetime | None,
    until: dt.datetime | None,
    verticals: tuple[str, ...],
    issuers: tuple[str, ...],
    limit: int,
) -> list[Event]:
    """Full-text only (Phase 1): ranked by ``ts_rank_cd`` over the weighted ``search_tsv``, newest first
    on ties. Phase 3 adds the vector half and RRF fusion (§7)."""
    query = func.websearch_to_tsquery("english", q)
    rank = func.ts_rank_cd(Event.search_tsv, query)
    stmt = select(Event).where(Event.search_tsv.bool_op("@@")(query))
    f = ApiFilter(since=since, until=until, verticals=verticals, issuers=issuers)
    stmt = stmt.where(*_api_conditions(f))
    return list(
        session.execute(stmt.order_by(rank.desc(), Event.published_at.desc(), Event.id.desc()).limit(limit)).scalars()
    )


def links_for(session: Session, event_id: uuid.UUID) -> list[tuple[str, EventLink, Event]]:
    """Every edge touching the event, with the event at the other end: ``("out"|"in", link, other)``."""
    out = session.execute(
        select(EventLink, Event)
        .join(Event, Event.id == EventLink.dst_event_id)
        .where(EventLink.src_event_id == event_id)
    ).all()
    inbound = session.execute(
        select(EventLink, Event)
        .join(Event, Event.id == EventLink.src_event_id)
        .where(EventLink.dst_event_id == event_id)
    ).all()
    rows = [("out", link, other) for link, other in out] + [("in", link, other) for link, other in inbound]
    return sorted(rows, key=lambda r: (-r[1].confidence, r[1].id))


def companies_for(session: Session, event_id: uuid.UUID) -> list[tuple[Company, EventCompany]]:
    rows = session.execute(
        select(Company, EventCompany)
        .join(EventCompany, EventCompany.company_id == Company.id)
        .where(EventCompany.event_id == event_id)
        .order_by(EventCompany.confidence.desc(), Company.key)
    ).all()
    return [(c, ec) for c, ec in rows]


def thread_brief(session: Session, thread_id: uuid.UUID | None) -> Thread | None:
    return session.get(Thread, thread_id) if thread_id else None


def retention_and_text(session: Session, event_id: uuid.UUID) -> tuple[RetentionPolicy, str | None] | None:
    """The event's source retention and its raw document's text; ``None`` if the event is unknown."""
    row = session.execute(
        select(Source.retention, RawDocument.text)
        .select_from(Event)
        .join(Source, Source.id == Event.source_id)
        .outerjoin(RawDocument, RawDocument.id == Event.raw_document_id)
        .where(Event.id == event_id)
    ).first()
    return (row[0], row[1]) if row else None


# ===========================================================================  hybrid search (§7)
RRF_K = 60
RRF_DEPTH = 50
#: A nearest-neighbour query always returns *something*; below this cosine it is noise, not a match.
VECTOR_MIN_COSINE = 0.5


@dataclass(frozen=True)
class Hit:
    event: Event
    score: float
    matched: str  # "fts" | "vector" | "both"


def _fts_ids(session: Session, q: str, f: ApiFilter, depth: int) -> list[uuid.UUID]:
    query = func.websearch_to_tsquery("english", q)
    stmt = (
        select(Event.id)
        .where(Event.search_tsv.bool_op("@@")(query), *_api_conditions(f))
        .order_by(func.ts_rank_cd(Event.search_tsv, query).desc(), Event.published_at.desc(), Event.id.desc())
        .limit(depth)
    )
    return list(session.execute(stmt).scalars())


def _vector_ids(session: Session, vector: list[float], f: ApiFilter, depth: int) -> list[uuid.UUID]:
    distance = EventEmbedding.embedding.cosine_distance(vector)
    stmt = (
        select(Event.id)
        .join(EventEmbedding, EventEmbedding.event_id == Event.id)
        .where((1 - distance) >= VECTOR_MIN_COSINE, *_api_conditions(f))
        .order_by(distance, Event.id)
        .limit(depth)
    )
    return list(session.execute(stmt).scalars())


def hybrid_search(
    session: Session, q: str, vector: list[float] | None, f: ApiFilter, *, limit: int
) -> list[Hit]:
    """§7 / F073: Reciprocal Rank Fusion, ``score = sum 1/(60 + rank)`` over the full-text list and the vector
    list (50 candidates each, ranks start at 1, a missing rank contributes nothing, filters apply to both lists
    before ranking). Ties: newest ``published_at``, then highest id. With no ``vector`` (no embeddings, or no model)
    it is keyword-only and ``matched`` is ``fts``."""
    fts = _fts_ids(session, q, f, RRF_DEPTH)
    vec = _vector_ids(session, vector, f, RRF_DEPTH) if vector is not None else []
    score: dict[uuid.UUID, float] = {}
    for ranking in (fts, vec):
        for rank, ident in enumerate(ranking, start=1):
            score[ident] = score.get(ident, 0.0) + 1.0 / (RRF_K + rank)
    events = by_ids(session, set(score))
    order = sorted(score, key=str, reverse=True)  # three stable passes: id desc, then newest, then best score
    order.sort(key=lambda i: events[i].published_at, reverse=True)
    order.sort(key=lambda i: score[i], reverse=True)
    out = []
    for ident in order[:limit]:
        matched = "both" if ident in fts and ident in vec else ("fts" if ident in fts else "vector")
        out.append(Hit(events[ident], score[ident], matched))
    return out


def vector_ids_for_ui(session: Session, vector: list[float] | None, depth: int = 20) -> tuple[uuid.UUID, ...]:
    """The ids the UI search adds to its keyword matches (the vector half of the hybrid)."""
    return tuple(_vector_ids(session, vector, ApiFilter(), depth)) if vector is not None else ()


def digest_eligible(session: Session, limit: int = 50) -> list[Event]:
    """§7 `/feed.xml`: the newest events with ``relevance >= 0.5`` that are not only `other`."""
    stmt = (
        select(Event)
        .where(
            Event.relevance_score >= 0.5,
            Event.verticals.overlap([Vertical.PAYMENTS, Vertical.LENDING]),
            Event.extraction_status.in_(
                (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)
            ),
        )
        .order_by(Event.published_at.desc(), Event.id.desc())
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())
