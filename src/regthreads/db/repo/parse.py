"""SQL for the parse stage (§2.2): raw documents that still lack text, and what happens to their events."""

from __future__ import annotations

import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from regthreads.db.models import Event, ExtractionStatus, RawDocument, Source, TextMethod

#: §2.5: a parse is retried at most 3 times, then the events fail (finding F038: the counter lives on
#: `raw_documents`, not in `events.extraction_meta`).
MAX_PARSE_ATTEMPTS = 3


def pending(session: Session, limit: int) -> list[tuple[RawDocument, Source]]:
    """Raw documents with no text yet — the `raw_documents_pending_idx` predicate, oldest first."""
    stmt = (
        select(RawDocument, Source)
        .join(Source, Source.id == RawDocument.source_id)
        .where(
            RawDocument.text.is_(None),
            RawDocument.text_method == TextMethod.NONE,
            RawDocument.parse_attempts < MAX_PARSE_ATTEMPTS,
        )
        .order_by(RawDocument.fetched_at, RawDocument.id)
        .limit(limit)
    )
    return [(r, s) for r, s in session.execute(stmt).all()]


def save_parsed(
    session: Session,
    raw: RawDocument,
    *,
    text: str | None,
    method: TextMethod,
    page_count: int | None,
    ocr_pages: int,
    language: str | None,
    keep_file: bool,
    note: str | None = None,
) -> None:
    """Write the parse outcome. ``text`` is already shaped by the retention policy."""
    raw.text = text
    raw.text_method = method
    raw.page_count = page_count
    raw.ocr_pages = ocr_pages
    raw.language = language
    raw.parse_error = note[:1000] if note else None  # a non-fatal note (OCR missing, scan truncated)
    if not keep_file:
        raw.storage_path = None  # §13.4-5
    session.flush()


def record_failure(session: Session, raw: RawDocument, error: str) -> bool:
    """Count a failed attempt. Returns True when this was the last one (the events then fail)."""
    raw.parse_attempts += 1
    raw.parse_error = error[:1000]
    session.flush()
    exhausted = raw.parse_attempts >= MAX_PARSE_ATTEMPTS
    if exhausted:
        session.execute(
            update(Event)
            .where(Event.raw_document_id == raw.id, Event.extraction_status == ExtractionStatus.PENDING)
            .values(extraction_status=ExtractionStatus.FAILED, review_reason="parse_failed")
        )
    return exhausted


def drop_events(session: Session, raw_id: uuid.UUID, reason: str) -> int:
    """§2.2: the parse stage drops non-English documents. The events stay, `skipped`, for the audit trail."""
    result = session.execute(
        update(Event)
        .where(Event.raw_document_id == raw_id, Event.extraction_status == ExtractionStatus.PENDING)
        .values(extraction_status=ExtractionStatus.SKIPPED, review_reason=reason)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def set_pdf_url(session: Session, raw_id: uuid.UUID, url: str) -> None:
    """Record the PDF a landing page links to, without overwriting one the adapter already knew."""
    session.execute(
        update(Event)
        .where(
            Event.raw_document_id == raw_id,
            Event.pdf_url.is_(None),
            Event.extraction_status != ExtractionStatus.REVIEWED,
        )
        .values(pdf_url=url)
    )


def set_excerpt(session: Session, raw_id: uuid.UUID, excerpt: str) -> None:
    session.execute(
        update(Event)
        .where(Event.raw_document_id == raw_id, Event.extraction_status != ExtractionStatus.REVIEWED)
        .values(excerpt=excerpt)
    )
