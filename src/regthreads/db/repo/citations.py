"""SQL for citation resolution (§6.2): aliases, `pending_references`, and the first edges in `event_links`."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Date, cast, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from regthreads.db.models import (
    Event,
    EventLink,
    ExtractionStatus,
    LinkOrigin,
    LinkType,
    PendingReference,
    ReferenceAlias,
)

#: Events whose citations are worth resolving: rules have produced `references_out` for them.
_RESOLVABLE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)


@dataclass(frozen=True)
class Target:
    event_id: uuid.UUID
    issuer: str
    published_at: dt.datetime
    confidence: float
    how: str  # "exact" | "trigram"


def changed_since(session: Session, watermark: dt.datetime | None, limit: int) -> list[Event]:
    """§6.2: events with citations that changed since the watermark, oldest change first."""
    # No `references_out` filter: a freshly arrived *cited* document has none, and is exactly the event
    # whose aliases may resolve other documents' pending citations.
    stmt = select(Event).where(Event.extraction_status.in_(_RESOLVABLE))
    if watermark is not None:
        stmt = stmt.where(Event.updated_at > watermark)
    return list(session.execute(stmt.order_by(Event.updated_at, Event.id).limit(limit)).scalars())


def exact(session: Session, alias: str) -> Target | None:
    row = session.execute(
        select(Event.id, Event.issuer, Event.published_at)
        .join(ReferenceAlias, ReferenceAlias.event_id == Event.id)
        .where(ReferenceAlias.alias == alias)
    ).first()
    return Target(row[0], row[1], row[2], 0.0, "exact") if row else None


def trigram(
    session: Session,
    alias: str,
    *,
    minimum: float,
    issuer_hint: str | None,
    cited_date: dt.date | None,
    tolerance_days: int,
) -> Target | None:
    """§6.1: ``pg_trgm`` similarity ≥ ``minimum`` on `reference_aliases.alias` **and** the cited date within
    ±``tolerance_days`` of the target's `published_at` (IST date). Without a cited date there is nothing to
    corroborate a fuzzy match, so none is made."""
    if cited_date is None:
        return None
    sim = func.similarity(ReferenceAlias.alias, alias)
    published_day = cast(func.timezone("Asia/Kolkata", Event.published_at), Date)
    stmt = (
        select(Event.id, Event.issuer, Event.published_at)
        .join(ReferenceAlias, ReferenceAlias.event_id == Event.id)
        .where(
            sim >= minimum,
            published_day.between(
                cited_date - dt.timedelta(days=tolerance_days), cited_date + dt.timedelta(days=tolerance_days)
            ),
        )
        .order_by(sim.desc())
        .limit(1)
    )
    if issuer_hint:
        stmt = stmt.where(Event.issuer == issuer_hint)
    row = session.execute(stmt).first()
    return Target(row[0], row[1], row[2], 0.0, "trigram") if row else None


def upsert_link(
    session: Session,
    src: uuid.UUID,
    dst: uuid.UUID,
    link_type: LinkType,
    confidence: float,
    origin: LinkOrigin,
    evidence: dict[str, Any],
) -> bool:
    """``UNIQUE (src, dst, link_type)``: ``True`` only when this created the edge."""
    if src == dst:
        return False
    created = session.execute(
        insert(EventLink)
        .values(
            src_event_id=src,
            dst_event_id=dst,
            link_type=link_type,
            confidence=confidence,
            origin=origin,
            evidence=literal(evidence, type_=JSONB),
        )
        .on_conflict_do_nothing(index_elements=["src_event_id", "dst_event_id", "link_type"])
        .returning(EventLink.id)
    ).scalar_one_or_none()
    return created is not None


def upsert_pending(
    session: Session,
    citing: uuid.UUID,
    cited_ref: str,
    raw: str,
    cited_date: dt.date | None,
    issuer_hint: str | None,
) -> bool:
    created = session.execute(
        insert(PendingReference)
        .values(
            citing_event_id=citing,
            cited_ref=cited_ref,
            cited_ref_raw=raw,
            cited_date=cited_date,
            issuer_hint=issuer_hint,
        )
        .on_conflict_do_nothing(index_elements=["citing_event_id", "cited_ref"])
        .returning(PendingReference.id)
    ).scalar_one_or_none()
    return created is not None


def mark_resolved(session: Session, citing: uuid.UUID, cited_ref: str, event_id: uuid.UUID) -> None:
    session.execute(
        update(PendingReference)
        .where(
            PendingReference.citing_event_id == citing,
            PendingReference.cited_ref == cited_ref,
            PendingReference.resolved_event_id.is_(None),
        )
        .values(resolved_event_id=event_id, resolved_at=dt.datetime.now(dt.UTC))
    )


def open_pending(session: Session, cited_refs: Collection[str] | None = None) -> list[PendingReference]:
    stmt = select(PendingReference).where(PendingReference.resolved_event_id.is_(None))
    if cited_refs is not None:
        if not cited_refs:
            return []
        stmt = stmt.where(PendingReference.cited_ref.in_(list(cited_refs)))
    return list(session.execute(stmt.order_by(PendingReference.id)).scalars())


def events_by_ids(session: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Event]:
    wanted = list(ids)
    if not wanted:
        return {}
    return {e.id: e for e in session.execute(select(Event).where(Event.id.in_(wanted))).scalars()}


def aliases_of(session: Session, event_id: uuid.UUID) -> list[str]:
    return list(session.execute(select(ReferenceAlias.alias).where(ReferenceAlias.event_id == event_id)).scalars())


def cited_targets(session: Session, src: uuid.UUID) -> list[tuple[uuid.UUID, str, dt.datetime, float]]:
    """Documents ``src`` already `cites`, as ``(id, issuer, published_at, confidence)``."""
    rows = session.execute(
        select(EventLink.dst_event_id, Event.issuer, Event.published_at, EventLink.confidence)
        .join(Event, Event.id == EventLink.dst_event_id)
        .where(EventLink.src_event_id == src, EventLink.link_type == LinkType.CITES)
    ).all()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


def count_open_pending(session: Session) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(PendingReference).where(PendingReference.resolved_event_id.is_(None))
        ).scalar_one()
    )
