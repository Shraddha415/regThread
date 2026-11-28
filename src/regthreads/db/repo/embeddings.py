"""SQL for `event_embeddings` (§3.2, §6.5): what still needs one, and nearest-neighbour queries (cosine)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import Event, EventEmbedding, ExtractionStatus, RawDocument

_EMBEDDABLE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)


def pending(session: Session, limit: int) -> list[tuple[Event, str | None]]:
    """§2.2: events with a finished extraction and no embedding, oldest first, with their stored text."""
    stmt = (
        select(Event, RawDocument.text)
        .outerjoin(RawDocument, RawDocument.id == Event.raw_document_id)
        .outerjoin(EventEmbedding, EventEmbedding.event_id == Event.id)
        .where(Event.extraction_status.in_(_EMBEDDABLE), EventEmbedding.event_id.is_(None))
        .order_by(Event.published_at, Event.id)
        .limit(limit)
    )
    return [(e, t) for e, t in session.execute(stmt).all()]


def insert_many(session: Session, rows: Sequence[tuple[uuid.UUID, str, list[float]]]) -> int:
    """``PRIMARY KEY (event_id)``: a second run inserts nothing. Returns how many rows were created."""
    if not rows:
        return 0
    stmt = (
        insert(EventEmbedding)
        .values([{"event_id": e, "model": m, "embedding": v} for e, m, v in rows])
        .on_conflict_do_nothing(index_elements=[EventEmbedding.event_id])
        .returning(EventEmbedding.event_id)
    )
    return len(session.execute(stmt).all())


def count(session: Session) -> int:
    return int(session.execute(select(func.count()).select_from(EventEmbedding)).scalar_one())


def vector_of(session: Session, event_id: uuid.UUID) -> list[float] | None:
    row = session.execute(select(EventEmbedding.embedding).where(EventEmbedding.event_id == event_id)).first()
    return [float(x) for x in row[0]] if row else None


def nearest(session: Session, event_id: uuid.UUID, *, window_days: int, k: int) -> list[tuple[Event, float]]:
    """§6.5: the ``k`` nearest embedded events whose ``published_at`` is within ±``window_days`` of this one.
    Returns ``(event, cosine similarity)``, most similar first; ties by event id for determinism."""
    me = session.get(Event, event_id)
    vec = vector_of(session, event_id)
    if me is None or vec is None:
        return []
    distance = EventEmbedding.embedding.cosine_distance(vec)
    window = dt.timedelta(days=window_days)
    stmt = (
        select(Event, (1 - distance).label("cos"))
        .join(EventEmbedding, EventEmbedding.event_id == Event.id)
        .where(
            Event.id != event_id,
            Event.published_at.between(me.published_at - window, me.published_at + window),
        )
        .order_by(distance, Event.id)
        .limit(k)
    )
    return [(e, float(c)) for e, c in session.execute(stmt).all()]


def nearest_to_vector(session: Session, vector: Sequence[float], limit: int) -> list[tuple[uuid.UUID, float]]:
    """Event ids nearest to a query vector, with cosine similarity (hybrid search, §7)."""
    distance = EventEmbedding.embedding.cosine_distance(list(vector))
    rows = session.execute(
        select(EventEmbedding.event_id, (1 - distance).label("cos"))
        .order_by(distance, EventEmbedding.event_id)
        .limit(limit)
    ).all()
    return [(r[0], float(r[1])) for r in rows]
