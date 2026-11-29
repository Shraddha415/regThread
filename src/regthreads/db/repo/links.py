"""SQL for the linking stages that are not citations: pairing (§6.3) and similarity (§6.5)."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from regthreads.db.models import DocKind, Event, EventEmbedding, EventLink, ExtractionStatus, LinkType

_DONE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)
PAIRABLE = (DocKind.CIRCULAR, DocKind.MASTER_DIRECTION, DocKind.NOTIFICATION, DocKind.DRAFT)


def press_releases_since(session: Session, watermark: dt.datetime | None, limit: int) -> list[Event]:
    stmt = select(Event).where(Event.doc_kind == DocKind.PRESS_RELEASE, Event.extraction_status.in_(_DONE))
    if watermark is not None:
        stmt = stmt.where(Event.updated_at > watermark)
    return list(session.execute(stmt.order_by(Event.updated_at, Event.id).limit(limit)).scalars())


def pairing_candidates(session: Session, pr: Event, window_days: int) -> list[Event]:
    """§6.3: same issuer, a pairable kind, ``|Δ published| <= window``."""
    window = dt.timedelta(days=window_days)
    stmt = (
        select(Event)
        .where(
            Event.id != pr.id,
            Event.issuer == pr.issuer,
            Event.doc_kind.in_(PAIRABLE),
            Event.published_at.between(pr.published_at - window, pr.published_at + window),
        )
        .order_by(Event.published_at, Event.id)
    )
    return list(session.execute(stmt).scalars())


def embedded_since(session: Session, watermark: dt.datetime | None, limit: int) -> list[tuple[Event, dt.datetime]]:
    """Events whose embedding was written after the watermark, oldest embedding first."""
    stmt = select(Event, EventEmbedding.created_at).join(EventEmbedding, EventEmbedding.event_id == Event.id)
    if watermark is not None:
        stmt = stmt.where(EventEmbedding.created_at > watermark)
    return [(e, c) for e, c in session.execute(stmt.order_by(EventEmbedding.created_at, Event.id).limit(limit)).all()]


def any_link_between(session: Session, a: uuid.UUID, b: uuid.UUID) -> bool:
    """§6.5: a pair already connected by *any* edge is skipped; rule edges dominate."""
    return (
        session.execute(
            select(EventLink.id)
            .where(
                or_(
                    and_(EventLink.src_event_id == a, EventLink.dst_event_id == b),
                    and_(EventLink.src_event_id == b, EventLink.dst_event_id == a),
                )
            )
            .limit(1)
        ).first()
        is not None
    )


def get_link(session: Session, src: uuid.UUID, dst: uuid.UUID, link_type: LinkType) -> EventLink | None:
    return session.execute(
        select(EventLink).where(
            EventLink.src_event_id == src, EventLink.dst_event_id == dst, EventLink.link_type == link_type
        )
    ).scalar_one_or_none()


def delete_link(session: Session, link_id: int) -> EventLink | None:
    """Delete one edge and return it (its endpoints are needed to rebuild the affected threads)."""
    link = session.get(EventLink, link_id)
    if link is None:
        return None
    session.delete(link)
    session.flush()
    return link
