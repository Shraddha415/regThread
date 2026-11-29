"""Row builders for Phase 1 integration tests."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from typing import Any

from sqlalchemy.orm import Session

from regthreads.db.models import (
    DocKind,
    Event,
    ExtractionStatus,
    FetchKind,
    RawDocument,
    RetentionPolicy,
    Source,
    SourceType,
    TextMethod,
)

PUBLISHED = dt.datetime(2026, 9, 22, 12, 0, tzinfo=dt.UTC)


def make_source(
    s: Session,
    key: str = "rbi_notifications",
    *,
    issuer: str = "RBI",
    retention: RetentionPolicy = RetentionPolicy.FULL,
    source_type: SourceType = SourceType.REGULATOR,
    is_fact_source: bool = True,
    enabled: bool = True,
    config: dict[str, Any] | None = None,
    url: str = "https://example.invalid/feed",
    fetch_kind: FetchKind = FetchKind.RSS,
) -> Source:
    source = Source(
        key=key,
        name=key,
        source_type=source_type,
        issuer=issuer,
        fetch_kind=fetch_kind,
        url=url,
        cadence_minutes=30,
        expected_max_gap_hours=72,
        retention=retention,
        is_fact_source=is_fact_source,
        enabled=enabled,
        config=config or {},
    )
    s.add(source)
    s.flush()
    return source


def make_raw(
    s: Session,
    source: Source,
    text: str | None = None,
    *,
    url: str | None = None,
    method: TextMethod = TextMethod.HTML,
    storage_path: str | None = None,
    content_hash: str | None = None,
    mime: str = "text/html",
) -> RawDocument:
    ident = uuid.uuid4().hex
    raw = RawDocument(
        source_id=source.id,
        url=url or f"https://example.invalid/{ident}",
        content_hash=content_hash or hashlib.sha256(ident.encode()).hexdigest(),
        mime=mime,
        storage_path=storage_path,
        text=text,
        text_method=method if text is not None else TextMethod.NONE,
    )
    s.add(raw)
    s.flush()
    return raw


def make_event(
    s: Session,
    source: Source,
    *,
    title: str = "A circular",
    raw: RawDocument | None = None,
    text: str | None = None,
    doc_kind: DocKind | None = DocKind.CIRCULAR,
    status: ExtractionStatus = ExtractionStatus.PENDING,
    published_at: dt.datetime = PUBLISHED,
    dedup_key: str | None = None,
    **extra: Any,
) -> Event:
    """An event on ``source``. With ``text`` it gets a parsed raw document, i.e. it is ready for the rules."""
    if raw is None and text is not None:
        raw = make_raw(s, source, text)
    key = dedup_key or f"{source.key}:https://example.invalid/{uuid.uuid4().hex}"
    event = Event(
        source_id=source.id,
        raw_document_id=raw.id if raw else None,
        source_type=source.source_type,
        issuer=source.issuer,
        title=title,
        url=f"https://example.invalid/page/{uuid.uuid4().hex}",
        published_at=published_at,
        doc_kind=doc_kind,
        content_hash=raw.content_hash if raw else uuid.uuid4().hex,
        dedup_key=key,
        is_fact_source=source.is_fact_source,
        extraction_status=status,
        **extra,
    )
    s.add(event)
    s.flush()
    return event
