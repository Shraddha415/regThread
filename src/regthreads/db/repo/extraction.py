"""SQL for the rules stage (§2.2 *extract-rules*, §5.0).

Two jobs: hand the runner the events it may touch, and write the result back — including the identity
step (§5.0) where a regulator event moves from its fetch-time ``"{source_key}:{url}"`` key to
``"{issuer}:{canonical reference}"`` and a duplicate found at that moment is dropped.

§13.4-3: nothing here ever selects or updates an ``extraction_status = 'reviewed'`` row.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, case, delete, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from regthreads.db.models import (
    Event,
    ExtractionStatus,
    PendingReference,
    RawDocument,
    ReferenceAlias,
    Source,
    SourceType,
    TextMethod,
)


def pending_for_rules(session: Session, limit: int) -> list[tuple[Event, RawDocument, Source]]:
    """Events still ``pending`` whose document has been parsed (§2.2)."""
    stmt = (
        select(Event, RawDocument, Source)
        .join(RawDocument, RawDocument.id == Event.raw_document_id)
        .join(Source, Source.id == Event.source_id)
        .where(Event.extraction_status == ExtractionStatus.PENDING, RawDocument.text_method != TextMethod.NONE)
        .order_by(Event.created_at, Event.id)
        .limit(limit)
    )
    return [(e, r, s) for e, r, s in session.execute(stmt).all()]


def write_rules(session: Session, event_id: uuid.UUID, values: dict[str, Any], meta_patch: dict[str, Any]) -> None:
    """Write the provisional fields. ``reviewed`` rows are excluded by the WHERE, not by caller discipline.

    ``meta_patch`` is *merged* into ``extraction_meta`` (jsonb ``||``) so keys written elsewhere — the
    listing's ``fetch`` block, ``duplicate_urls`` from :func:`apply_identity` — survive.
    """
    session.execute(
        update(Event)
        .where(Event.id == event_id, Event.extraction_status != ExtractionStatus.REVIEWED)
        .values(
            updated_at=dt.datetime.now(dt.UTC),
            extraction_meta=Event.extraction_meta.op("||")(literal(meta_patch, type_=JSONB)),
            **values,
        )
    )


@dataclass(frozen=True)
class IdentityOutcome:
    #: "keyed" (re-keyed to the reference form), "dropped" (this event was a duplicate and is gone),
    #: "replaced" (a newer duplicate was removed and this one took the key), "unchanged"
    status: str
    #: Event that survived, when this one was dropped.
    survivor_id: uuid.UUID | None = None
    aliases: tuple[str, ...] = ()


def apply_identity(
    session: Session,
    event: Event,
    *,
    reference_number: str,
    aliases: list[tuple[str, str]],
) -> IdentityOutcome:
    """§5.0: re-key to ``"{issuer}:{reference}"`` and merge on conflict, keeping the older row.

    Findings F050/F051 say the collision happens here, at the re-key — not at insert, where the reference
    is still NULL. The loser's URL is kept in the survivor's ``extraction_meta.duplicate_urls`` and its
    ``raw_documents`` row stays (so the fetch driver still recognises the URL and never refetches it).
    A ``reviewed`` row always survives (§13.4-3).
    """
    new_key = f"{event.issuer}:{reference_number}"
    other = session.execute(
        select(Event)
        .where(
            Event.id != event.id,
            or_(
                Event.dedup_key == new_key,
                and_(Event.issuer == event.issuer, Event.reference_number == reference_number),
            ),
        )
        .limit(1)
    ).scalar_one_or_none()

    if other is not None:
        other_older = (other.created_at, other.id) <= (event.created_at, event.id)
        # A row already past the rules stage (extracted, threaded, maybe a thread's root, maybe reviewed) is never
        # deleted for a row that has only just arrived, whatever their ages; two unprocessed rows keep the older.
        other_processed = other.extraction_status != ExtractionStatus.PENDING
        if other_processed or other_older:
            _note_duplicate(session, other, event.url)
            _remove(session, event.id)
            return IdentityOutcome("dropped", survivor_id=other.id)
        _note_duplicate(session, event, other.url)
        _remove(session, other.id)

    session.execute(
        update(Event)
        .where(Event.id == event.id)
        .values(dedup_key=new_key, reference_number=reference_number, updated_at=dt.datetime.now(dt.UTC))
    )
    owned = _claim_aliases(session, event.id, aliases)
    session.execute(update(Event).where(Event.id == event.id).values(reference_aliases=owned))
    return IdentityOutcome("replaced" if other is not None else "keyed", aliases=tuple(owned))


def _note_duplicate(session: Session, survivor: Event, url: str) -> None:
    meta = dict(survivor.extraction_meta or {})
    urls = list(meta.get("duplicate_urls", []))
    if url not in urls and url != survivor.url:
        urls.append(url)
    meta["duplicate_urls"] = urls
    session.execute(update(Event).where(Event.id == survivor.id).values(extraction_meta=meta))


def _remove(session: Session, event_id: uuid.UUID) -> None:
    """Delete an event. The only FK without ``ON DELETE CASCADE`` that a fresh event can have is a
    pending-reference resolution, which is cleared first so the citer's citation is retried."""
    session.execute(
        update(PendingReference)
        .where(PendingReference.resolved_event_id == event_id)
        .values(resolved_event_id=None, resolved_at=None)
    )
    session.execute(delete(Event).where(Event.id == event_id))


def _claim_aliases(session: Session, event_id: uuid.UUID, aliases: list[tuple[str, str]]) -> list[str]:
    """Insert ``reference_aliases`` rows; an alias another event already owns is left with its owner."""
    if aliases:
        session.execute(
            insert(ReferenceAlias)
            .values([{"alias": a, "event_id": event_id, "kind": k} for a, k in aliases])
            .on_conflict_do_nothing(index_elements=[ReferenceAlias.alias])
        )
    mine = set(session.execute(select(ReferenceAlias.alias).where(ReferenceAlias.event_id == event_id)).scalars())
    return [a for a, _ in aliases if a in mine]


MAX_RULES_ATTEMPTS = 3


def record_rules_failure(session: Session, event_id: uuid.UUID, error: str) -> bool:
    """Count a crashed rules run in ``extraction_meta.rules_attempts``; at 3 the event is ``failed``
    (§2.5) instead of being retried by every tick forever. Returns True when it just failed."""
    attempts = (
        session.execute(
            select(Event.extraction_meta["rules_attempts"].as_integer()).where(Event.id == event_id)
        ).scalar_one_or_none()
        or 0
    )
    attempts += 1
    patch: dict[str, Any] = {"rules_attempts": attempts, "rules_error": error[:500]}
    failed = attempts >= MAX_RULES_ATTEMPTS
    values: dict[str, Any] = {"extraction_meta": Event.extraction_meta.op("||")(literal(patch, type_=JSONB))}
    if failed:
        values.update(extraction_status=ExtractionStatus.FAILED, review_reason="rules_error")
    session.execute(
        update(Event).where(Event.id == event_id, Event.extraction_status == ExtractionStatus.PENDING).values(**values)
    )
    return failed


# --------------------------------------------------------------------------- the LLM stage (§2.2 extract-llm)
MAX_LLM_FAILURES = 2
_SOURCE_RANK = case(
    (Event.source_type == SourceType.REGULATOR, 0),
    (Event.source_type == SourceType.EXCHANGE, 1),
    else_=2,
)


def llm_candidates(
    session: Session, version: int, limit: int, *, oldest_first: bool = False
) -> list[tuple[Event, RawDocument | None, Source]]:
    """§5.6: ``rules_done`` events, plus ``llm_done`` ones below the current ``EXTRACTION_VERSION``
    (re-extraction, oldest first). Regulators by relevance first, then exchanges, then the rest. Events
    that failed validation twice are left alone. ``reviewed`` rows are never selected (§13.4-3)."""
    failures = Event.extraction_meta["llm_failures"].as_integer()
    order = (
        (Event.published_at, Event.id)
        if oldest_first
        else (_SOURCE_RANK, Event.relevance_score.desc(), Event.published_at.desc(), Event.id)
    )
    stmt = (
        select(Event, RawDocument, Source)
        .join(Source, Source.id == Event.source_id)
        .outerjoin(RawDocument, RawDocument.id == Event.raw_document_id)
        .where(
            or_(
                Event.extraction_status == ExtractionStatus.RULES_DONE,
                and_(Event.extraction_status == ExtractionStatus.LLM_DONE, Event.extraction_version < version),
            ),
            or_(failures.is_(None), failures < MAX_LLM_FAILURES),
        )
        .order_by(*order)
        .limit(limit)
    )  # backfill (§5.6): oldest first, so a partial run leaves the newest, most-read documents for the live path
    return [(e, r, s) for e, r, s in session.execute(stmt).all()]


def write_llm(
    session: Session,
    event_id: uuid.UUID,
    values: dict[str, Any],
    meta_patch: dict[str, Any],
    *,
    model: str,
    version: int,
) -> None:
    """Merge result -> row, status ``llm_done``. The WHERE refuses ``reviewed`` rows."""
    session.execute(
        update(Event)
        .where(Event.id == event_id, Event.extraction_status != ExtractionStatus.REVIEWED)
        .values(
            updated_at=dt.datetime.now(dt.UTC),
            extraction_status=ExtractionStatus.LLM_DONE,
            extraction_model=model,
            extraction_version=version,
            extraction_meta=Event.extraction_meta.op("||")(literal(meta_patch, type_=JSONB)),
            **values,
        )
    )


def mark_skipped(session: Session, event_id: uuid.UUID, reason: str) -> None:
    """Irrelevant to the LLM (§2.2): the event keeps its rules result and leaves the queue."""
    session.execute(
        update(Event)
        .where(Event.id == event_id, Event.extraction_status == ExtractionStatus.RULES_DONE)
        .values(extraction_status=ExtractionStatus.SKIPPED, review_reason=reason, updated_at=dt.datetime.now(dt.UTC))
    )


def record_llm_failure(session: Session, event_id: uuid.UUID, error: str) -> None:
    """Schema-invalid after the repair retry: stays ``rules_done``, flagged, counted (§5.6)."""
    current = session.execute(
        select(Event.extraction_meta["llm_failures"].as_integer()).where(Event.id == event_id)
    ).scalar_one_or_none() or 0
    patch = {"llm_failures": current + 1, "llm_error": error[:500]}
    session.execute(
        update(Event)
        .where(Event.id == event_id, Event.extraction_status != ExtractionStatus.REVIEWED)
        .values(
            needs_review=True,
            review_reason="llm_schema_invalid",
            extraction_meta=Event.extraction_meta.op("||")(literal(patch, type_=JSONB)),
            updated_at=dt.datetime.now(dt.UTC),
        )
    )


def merge_meta(session: Session, event_id: uuid.UUID, patch: dict[str, Any]) -> None:
    """Merge keys into ``extraction_meta`` without touching status or any field. ``reviewed`` rows are refused."""
    session.execute(
        update(Event)
        .where(Event.id == event_id, Event.extraction_status != ExtractionStatus.REVIEWED)
        .values(extraction_meta=Event.extraction_meta.op("||")(literal(patch, type_=JSONB)))
    )
