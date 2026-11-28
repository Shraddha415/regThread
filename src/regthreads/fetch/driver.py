"""The generic fetch run loop (§4.1).

``list_items`` → drop what we already hold → ``resolve_document`` → download through `PoliteClient` →
`content_hash` dedup → `raw_documents` (bytes spooled to ``DATA_DIR/raw``) → event stub with
``ON CONFLICT (dedup_key) DO NOTHING`` → `fetch_runs`.

Decisions taken here (all in `decision.md`):

* **Validators go on the listing request only** (D-041). The adapter makes that request through
  :meth:`RunState.listing_request`; document downloads below never carry an ETag.
* **The breaker persists through this module** (D-042): its state is loaded from `sources.config` before
  the run and written back after. Only *listing* failures count towards it — a 404 on one PDF is an item
  problem, and five of them must not take a whole regulator offline for six hours. Document failures
  show up as a `partial` run and in `fetch_runs.error`.
* **A missing ``published_at`` is filled here, not by the adapter** (F043): the fetch time, with
  ``published_at_confidence = 0.3``, which the rules stage may overwrite once it has read the document.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import RunStatus, Source
from regthreads.db.repo import fetch as fetch_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.fetch import storage
from regthreads.fetch.base import ListingItem, RawDocRef, RunState, SourceAdapter, SourceView, get_adapter
from regthreads.fetch.http import FetchError, PoliteClient
from regthreads.logging import get_logger

log = get_logger(__name__)

#: A first run must not hammer a regulator with a whole archive (NFR-4); backfill raises this (Phase 5).
DEFAULT_MAX_NEW_PER_RUN = 50
FALLBACK_PUBLISHED_CONFIDENCE = 0.3


@dataclass
class FetchReport:
    source_key: str
    #: ok | partial | error | skipped (304) | degraded (breaker open) | switched_off | no_adapter
    status: str
    items_seen: int = 0
    items_new: int = 0
    items_known: int = 0
    duplicates: int = 0
    errors: list[str] = field(default_factory=list)
    #: 401/403 on a document: a members-only circular. Counted apart from errors and never a breaker failure.
    restricted: list[str] = field(default_factory=list)


def run(
    session: Session,
    source: Source,
    client: PoliteClient,
    *,
    data_dir: Path,
    adapter: SourceAdapter | None = None,
) -> FetchReport:
    """One fetch run for one source. Never raises for a source-side failure; it records it."""
    if not features.is_enabled(session, "fetch"):
        log.info("fetch.skipped", source=source.key, reason="feature 'fetch' is switched off")
        return FetchReport(source.key, "switched_off")
    adapter = adapter or get_adapter(source.key)
    if adapter is None:
        log.info("fetch.no_adapter", source=source.key)
        return FetchReport(source.key, "no_adapter")

    view = SourceView.of(source)
    breaker = client.breaker_state(source.key)
    breaker.consecutive_failures, until = sources_repo.load_breaker(source)
    client.load_breaker(source.key, until)
    if breaker.is_open(client.now()):
        log.warning("fetch.degraded", source=source.key, until=str(until))
        return FetchReport(source.key, "degraded")

    etag, last_modified = fetch_repo.last_validators(session, source.id)
    state = RunState(
        prev_etag=etag,
        prev_last_modified=last_modified,
        prev_listing_hash=fetch_repo.last_listing_hash(session, source.id),
    )
    row = fetch_repo.start_run(session, source.id)
    report = FetchReport(source.key, "ok")

    try:
        listed = adapter.list_items(client, view, state)
    except FetchError as exc:
        report.status = "error"
        report.errors.append(str(exc))
        listed = []

    if report.status != "error" and state.not_modified:
        report.status = "skipped"
    elif report.status != "error":
        _ingest_all(session, source, view, adapter, client, listed, data_dir, report)

    status = {"ok": RunStatus.OK, "partial": RunStatus.PARTIAL, "error": RunStatus.ERROR, "skipped": RunStatus.SKIPPED}
    fetch_repo.finish_run(
        session,
        row,
        status=status[report.status],
        http_status=state.http_status,
        items_seen=report.items_seen,
        items_new=report.items_new,
        error="; ".join(report.errors) or None,
        etag=(state.etag or state.prev_etag) if state.not_modified else state.etag,
        last_modified=(state.last_modified or state.prev_last_modified) if state.not_modified else state.last_modified,
        listing_hash=state.listing_hash,
    )
    sources_repo.save_breaker(session, source.id, breaker.consecutive_failures, breaker.degraded_until)
    if breaker.degraded_until is not None:
        log.warning("fetch.circuit_open", source=source.key, until=breaker.degraded_until.isoformat())
    log.info(
        "fetch.done",
        source=source.key,
        status=report.status,
        seen=report.items_seen,
        new=report.items_new,
        known=report.items_known,
        errors=len(report.errors),
    )
    return report


def _ingest_all(
    session: Session,
    source: Source,
    view: SourceView,
    adapter: SourceAdapter,
    client: PoliteClient,
    listed: list[ListingItem],
    data_dir: Path,
    report: FetchReport,
) -> None:
    skip = [str(p) for p in source.config.get("skip_url_patterns", [])]  # e.g. Hindi paths (§4.3)
    items = [i for i in listed if not any(p in i.url or p in i.doc_url for p in skip)]
    report.items_seen = len(items)

    known_urls, known_ids = fetch_repo.known_items(
        session, source.id, (i.doc_url for i in items), (i.external_id for i in items)
    )
    fresh: list[ListingItem] = []
    for item in items:
        if item.doc_url in known_urls or (item.external_id and item.external_id in known_ids):
            report.items_known += 1
            if item.extra:
                fetch_repo.attach_listing_metadata(session, item.doc_url, item.extra)
        else:
            fresh.append(item)

    cap = int(source.config.get("max_new_per_run", DEFAULT_MAX_NEW_PER_RUN))
    for item in fresh[:cap]:
        try:
            with session.begin_nested():
                created = _ingest_one(session, source, view, adapter, client, item, data_dir)
        except FetchError as exc:
            if re.search(r"HTTP 40[13]\b", str(exc)):
                report.restricted.append(item.doc_url)
                log.info("fetch.restricted", source=source.key, url=item.doc_url)
                continue
            report.errors.append(f"{item.doc_url}: {exc}")
            log.warning("fetch.item_failed", source=source.key, url=item.doc_url, error=str(exc))
            continue
        if created:
            report.items_new += 1
        else:
            report.duplicates += 1
    if len(fresh) > cap:
        log.info("fetch.capped", source=source.key, pending=len(fresh) - cap)
    if report.errors:
        report.status = "partial" if report.items_new or report.items_known else "error"


def _ingest_one(
    session: Session,
    source: Source,
    view: SourceView,
    adapter: SourceAdapter,
    client: PoliteClient,
    item: ListingItem,
    data_dir: Path,
) -> bool:
    """Download (or take the inline body), store, and insert the stub. ``True`` if an event was created."""
    mime: str | None
    if item.inline_body is not None:
        content, mime, final_url = item.inline_body.encode("utf-8"), item.inline_mime, item.doc_url
        etag: str | None = None
        last_modified: str | None = None
    else:
        url = adapter.resolve_document(client, item)
        resp = client.get(url)  # D-041: no validators on a document; D-042: failures here don't trip the breaker
        content, mime, final_url = resp.content, resp.mime, resp.final_url
        etag, last_modified = resp.etag, resp.last_modified

    digest = hashlib.sha256(content).hexdigest()
    path = storage.write(data_dir, digest, mime, content)
    raw_id, _created = fetch_repo.insert_raw_document(
        session,
        source_id=source.id,
        url=item.doc_url,
        final_url=final_url,
        content_hash=digest,
        mime=mime,
        size_bytes=len(content),
        storage_path=path,
        etag=etag,
        last_modified=last_modified,
    )

    confidence = 1.0
    if item.published_at is None:
        item = item.model_copy(update={"published_at": dt.datetime.now(dt.UTC)})
        confidence = FALLBACK_PUBLISHED_CONFIDENCE
    stub = adapter.to_event_stub(item, RawDocRef(url=item.doc_url, content_hash=digest, mime=mime), view)
    values = stub.model_dump()
    values.update(source_id=source.id, raw_document_id=raw_id, content_hash=digest)
    if confidence < 1.0:
        values["published_at_confidence"] = confidence
    return fetch_repo.insert_event_stub(session, values) is not None
