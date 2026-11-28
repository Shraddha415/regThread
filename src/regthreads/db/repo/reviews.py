"""SQL for manual review (§7 `POST /events/{id}/review`): corrections, the `reviews` audit log, and gold promotion."""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from regthreads.db.models import (
    ChangeType,
    DocKind,
    EffectiveDateKind,
    Event,
    ExtractionStatus,
    GoldItem,
    Review,
    Vertical,
)

#: Fields a reviewer may correct, and how each value is turned into what the column stores.
COERCE: dict[str, Any] = {
    "effective_date": lambda v: dt.date.fromisoformat(v) if v else None,
    "effective_date_kind": EffectiveDateKind,
    "applies_to": list,
    "applies_to_exclusions": list,
    "change_type": lambda v: ChangeType(v) if v else None,
    "verticals": lambda v: [Vertical(x) for x in v],
    "relevance_score": float,
    "summary": lambda v: str(v) if v is not None else None,
    "doc_kind": lambda v: DocKind(v) if v else None,
    "needs_review": bool,
}
FIELDS = tuple(COERCE)


def _plain(value: Any) -> Any:
    """A column value as JSON for the `reviews` audit row."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dt.date):
        return value.isoformat()
    return getattr(value, "value", value)


def apply_review(session: Session, event: Event, fields: dict[str, Any], reviewer: str) -> list[str]:
    """Write the corrections, log each *changed* field in `reviews`, record ``{source: 'manual', reviewer}`` in
    ``extraction_meta`` and mark the event ``reviewed`` (read-only to every extraction stage, §13.4-3). Returns the
    names of the fields that actually changed. Values are validated by the caller; this raises on a bad one."""
    changed: list[str] = []
    meta = dict(event.extraction_meta or {})
    for name, raw in fields.items():
        new = COERCE[name](raw)
        old = getattr(event, name)
        if _plain(old) == _plain(new):
            continue
        session.add(
            Review(event_id=event.id, field=name, old_value=_plain(old), new_value=_plain(new), reviewer=reviewer)
        )
        setattr(event, name, new)
        meta[name] = {"source": "manual", "confidence": 1.0, "alt": [_plain(old)], "reviewer": reviewer}
        changed.append(name)
    if "needs_review" not in fields:
        event.needs_review, event.review_reason = False, None  # a person has looked at it
    elif not event.needs_review:
        event.review_reason = None
    event.extraction_meta = meta
    event.extraction_status = ExtractionStatus.REVIEWED
    event.updated_at = dt.datetime.now(dt.UTC)
    session.flush()
    return changed


def promote_to_gold(session: Session, event: Event, expected: dict[str, Any], reviewer: str) -> GoldItem:
    """`gold_items` row with the corrected fields as ``expected``; one per document (``raw_document_hash`` unique)."""
    existing = session.execute(
        select(GoldItem).where(GoldItem.raw_document_hash == event.content_hash)
    ).scalar_one_or_none()
    if existing is not None:
        existing.expected, existing.labeled_by = expected, reviewer
        session.flush()
        return existing
    item = GoldItem(
        event_id=event.id, raw_document_hash=event.content_hash, url=event.url, expected=expected, labeled_by=reviewer,
        notes="promoted from the review queue",
    )  # fmt: skip
    session.add(item)
    session.flush()
    return item


def review_queue(session: Session, limit: int = 100) -> list[Event]:
    """Items flagged for a person: ``needs_review`` and not yet ``reviewed``, newest first."""
    return list(
        session.execute(
            select(Event)
            .where(Event.needs_review, Event.extraction_status != ExtractionStatus.REVIEWED)
            .order_by(Event.published_at.desc(), Event.id.desc())
            .limit(limit)
        ).scalars()
    )
