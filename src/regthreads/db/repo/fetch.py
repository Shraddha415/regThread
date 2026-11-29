"""SQL for the fetch stage: `fetch_runs`, `raw_documents` and the event stubs (§2.2, §4.1)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from regthreads.db.models import Event, ExtractionStatus, FetchRun, RawDocument, RunStatus, TextMethod


def last_validators(session: Session, source_id: int) -> tuple[str | None, str | None]:
    """ETag / Last-Modified of the latest run that got an answer (D-041: for the listing request only)."""
    row = session.execute(
        select(FetchRun.etag, FetchRun.last_modified)
        .where(
            FetchRun.source_id == source_id,
            FetchRun.status.in_((RunStatus.OK, RunStatus.PARTIAL, RunStatus.SKIPPED)),
            (FetchRun.etag.is_not(None)) | (FetchRun.last_modified.is_not(None)),
        )
        .order_by(FetchRun.started_at.desc(), FetchRun.id.desc())
        .limit(1)
    ).first()
    return (row[0], row[1]) if row else (None, None)


def last_listing_hash(session: Session, source_id: int) -> str | None:
    """The listing hash of the latest *fully good* run (``partial`` is excluded: its failed items must be
    retried even if the page did not change)."""
    return session.execute(
        select(FetchRun.listing_hash)
        .where(
            FetchRun.source_id == source_id,
            FetchRun.status.in_((RunStatus.OK, RunStatus.SKIPPED)),
            FetchRun.listing_hash.is_not(None),
        )
        .order_by(FetchRun.started_at.desc(), FetchRun.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def start_run(session: Session, source_id: int) -> FetchRun:
    run = FetchRun(source_id=source_id, status=RunStatus.RUNNING)
    session.add(run)
    session.flush()
    return run


def finish_run(
    session: Session,
    run: FetchRun,
    *,
    status: RunStatus,
    http_status: int | None,
    items_seen: int,
    items_new: int,
    error: str | None,
    etag: str | None,
    last_modified: str | None,
    listing_hash: str | None,
) -> None:
    run.status = status
    run.finished_at = dt.datetime.now(dt.UTC)
    run.http_status = http_status
    run.items_seen = items_seen
    run.items_new = items_new
    run.error = error[:2000] if error else None
    run.etag = etag
    run.last_modified = last_modified
    run.listing_hash = listing_hash
    session.flush()


def known_items(
    session: Session, source_id: int, urls: Iterable[str], external_ids: Iterable[str | None]
) -> tuple[set[str], set[str]]:
    """§4.1: which candidate items we already hold. Returns ``(urls in raw_documents, external ids of
    this source's events)``. The URL test is global on purpose: the same RBI page reached through the feed
    and through the index is one document."""
    urls = list(urls)
    ids = [i for i in external_ids if i]
    seen_urls = (
        set(session.execute(select(RawDocument.url).where(RawDocument.url.in_(urls))).scalars()) if urls else set()
    )
    seen_ids = (
        set(
            session.execute(
                select(Event.external_id).where(Event.source_id == source_id, Event.external_id.in_(ids))
            ).scalars()
        )
        if ids
        else set()
    )
    return seen_urls, {i for i in seen_ids if i}


def insert_raw_document(
    session: Session,
    *,
    source_id: int,
    url: str,
    final_url: str | None,
    content_hash: str,
    mime: str | None,
    size_bytes: int,
    storage_path: str | None,
    etag: str | None,
    last_modified: str | None,
    text: str | None = None,
    text_method: TextMethod = TextMethod.NONE,
) -> tuple[uuid.UUID, bool]:
    """``ON CONFLICT (content_hash) DO NOTHING``; returns ``(id, created)`` either way (§5.0)."""
    stmt = (
        insert(RawDocument)
        .values(
            source_id=source_id,
            url=url,
            final_url=final_url,
            content_hash=content_hash,
            mime=mime,
            size_bytes=size_bytes,
            storage_path=storage_path,
            http_etag=etag,
            http_last_modified=last_modified,
            text=text,
            text_method=text_method,
        )
        .on_conflict_do_nothing(index_elements=[RawDocument.content_hash])
        .returning(RawDocument.id)
    )
    created = session.execute(stmt).scalar_one_or_none()
    if created is not None:
        return created, True
    existing = session.execute(select(RawDocument.id).where(RawDocument.content_hash == content_hash)).scalar_one()
    return existing, False


def insert_event_stub(session: Session, values: dict[str, Any]) -> uuid.UUID | None:
    """§4.1: ``ON CONFLICT (dedup_key) DO NOTHING``. ``None`` means it was already there."""
    stmt = (
        insert(Event)
        .values(extraction_status=ExtractionStatus.PENDING, **values)
        .on_conflict_do_nothing(index_elements=[Event.dedup_key])
        .returning(Event.id)
    )
    return session.execute(stmt).scalar_one_or_none()


def attach_listing_metadata(session: Session, doc_url: str, meta: dict[str, Any]) -> int:
    """Give an event that was ingested from another source the listing's metadata (§4.3: the RBI index's
    *Meant For* and *Department* are authoritative, but the feed usually arrives first).

    Only fills an empty ``extraction_meta.fetch``; never touches a reviewed row (§13.4-3). A row whose
    rules already ran goes back to ``pending`` so they run again with the new hints (rules are
    idempotent). Returns how many events changed.
    """
    holder = select(RawDocument.id).where(RawDocument.url == doc_url)
    changed = session.execute(
        update(Event)
        .where(
            Event.raw_document_id.in_(holder),
            Event.extraction_status != ExtractionStatus.REVIEWED,
            Event.extraction_meta["fetch"].is_(None),
        )
        .values(extraction_meta=Event.extraction_meta.op("||")(literal({"fetch": meta}, type_=JSONB)))
        .returning(Event.id)
    ).all()
    if changed:
        session.execute(
            update(Event)
            .where(Event.id.in_([r[0] for r in changed]), Event.extraction_status == ExtractionStatus.RULES_DONE)
            .values(extraction_status=ExtractionStatus.PENDING)
        )
    return len(changed)
