"""SQL for the gold-set tooling (§11): find the events a gold item refers to, and pick labelling candidates."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import String, func, select
from sqlalchemy.orm import Session

from regthreads.db.models import Event, ExtractionStatus, RawDocument, Source


def by_hashes(session: Session, hashes: Collection[str]) -> dict[str, tuple[Event, RawDocument | None, Source]]:
    """Events whose `content_hash` equals a gold item's `raw_document_hash` (the stable way to re-attach)."""
    if not hashes:
        return {}
    rows = session.execute(
        select(Event, RawDocument, Source)
        .join(Source, Source.id == Event.source_id)
        .outerjoin(RawDocument, RawDocument.id == Event.raw_document_id)
        .where(Event.content_hash.in_(list(hashes)))
        .order_by(Event.created_at)
    ).all()
    out: dict[str, tuple[Event, RawDocument | None, Source]] = {}
    for event, raw, source in rows:
        out.setdefault(event.content_hash, (event, raw, source))
    return out


def candidates(session: Session, n: int, *, stratify: bool) -> list[Event]:
    """Extracted events to label. ``stratify`` takes issuers round-robin so one source cannot fill the file."""
    stmt = (
        select(Event)
        .where(Event.extraction_status.in_((ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE)))
        .order_by(func.md5(Event.id.cast(String)))  # a stable pseudo-random order
    )
    events = list(session.execute(stmt).scalars())
    if not stratify:
        return events[:n]
    by_issuer: dict[str, list[Event]] = {}
    for e in events:
        by_issuer.setdefault(e.issuer, []).append(e)
    picked: list[Event] = []
    while len(picked) < n and any(by_issuer.values()):
        for issuer in sorted(by_issuer):
            if by_issuer[issuer] and len(picked) < n:
                picked.append(by_issuer[issuer].pop(0))
    return picked
