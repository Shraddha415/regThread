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
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import load_config
from regthreads.db.models import AlertKind, RetentionPolicy, RunStatus, Source, SourceType, TextMethod
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import companies as companies_repo
from regthreads.db.repo import fetch as fetch_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.extract.rules import relevance
from regthreads.fetch import storage
from regthreads.fetch.base import ListingItem, RawDocRef, RunState, SourceAdapter, SourceView, get_adapter
from regthreads.fetch.http import FetchError, PoliteClient
from regthreads.logging import get_logger
from regthreads.parse.html import html_to_text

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
    #: editorial/community items dropped by the keyword gate (never stored)
    gated: int = 0


def run(
    session: Session,
    source: Source,
    client: PoliteClient,
    *,
    data_dir: Path,
    adapter: SourceAdapter | None = None,
    light: LightHook | None = None,
) -> FetchReport:
    """One fetch run for one source. Never raises for a source-side failure; it records it."""
    if not features.is_enabled(session, "fetch"):
        log.info("fetch.skipped", source=source.key, reason="feature 'fetch' is switched off")
        return FetchReport(source.key, "switched_off")
    adapter = adapter or get_adapter(source.key)
    if adapter is None:
        log.info("fetch.no_adapter", source=source.key)
        return FetchReport(source.key, "no_adapter")

    # F063: an adapter reads no tables, so what it needs from the database is handed to it
    view = SourceView.of(
        source, {"scrips": companies_repo.scrips(session)} if source.config.get("scrip_param") else None
    )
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
        _ingest_all(session, source, view, adapter, client, listed, data_dir, report, light)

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
        # §2.5: the run that trips the breaker raises the alert; later runs return early as `degraded`, and the
        # health run re-alerts once per IST day while it stays open (§8.2).
        alerts_repo.raise_once(
            session, AlertKind.CIRCUIT_OPEN,
            f"{source.key}: {breaker.consecutive_failures} consecutive fetch failures; paused until "
            f"{breaker.degraded_until.isoformat()}",
            source_id=source.id,
        )  # fmt: skip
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


LightHook = Callable[[Session, uuid.UUID, ListingItem, str], None]
EXCERPT_CHARS = 300


def _gated(session: Session, items: list[ListingItem], report: FetchReport) -> list[ListingItem]:
    """§5.5: editorial and community items need an `editorial_gate` hit on title + feed summary to be stored at
    all. With the `relevance_gate` switch off everything passes."""
    gate_on = features.is_enabled(session, "relevance_gate")
    keywords = load_config().keywords if gate_on else None
    kept = []
    for item in items:
        summary = str(item.extra.get("feed_summary", ""))
        if keywords is None or relevance.passes_editorial_gate(keywords, title=item.title, text=summary):
            kept.append(item)
        else:
            report.gated += 1
    return kept


def _ingest_in_memory(
    session: Session,
    source: Source,
    view: SourceView,
    adapter: SourceAdapter,
    client: PoliteClient,
    item: ListingItem,
    light: LightHook | None,
) -> bool:
    """§13.4-5 / §4.3: a source whose retention is not `full`. The body is fetched and held **in memory only**:
    it is never written to disk or to `raw_documents.text`. What persists is the title, the URL, a <= 300
    character excerpt *of the feed summary*, and (from the light pass) an own-words summary."""
    content: bytes | None = None
    mime: str | None = None
    if item.inline_body is not None:
        content, mime = item.inline_body.encode("utf-8"), item.inline_mime
    else:
        try:
            resp = client.get(adapter.resolve_document(client, item))
            content, mime = resp.content, resp.mime
        except FetchError as exc:  # a paywalled or missing article still yields its feed summary
            log.info("fetch.article_unavailable", source=source.key, url=item.doc_url, error=str(exc)[:120])
    body = html_to_text(content) if content else ""
    summary = str(item.extra.get("feed_summary") or "")
    # only ever the feed's own summary: with none, nothing of the article body is kept (§13.4-5)
    excerpt = (summary[:EXCERPT_CHARS] or None) if source.retention == RetentionPolicy.EXCERPT else None
    digest = hashlib.sha256(content if content else f"{item.url}\n{item.title}".encode()).hexdigest()
    raw_id, _created = fetch_repo.insert_raw_document(
        session, source_id=source.id, url=item.doc_url, final_url=item.doc_url, content_hash=digest, mime=mime,
        size_bytes=len(content or b""), storage_path=None, etag=None, last_modified=None,
        text=excerpt, text_method=TextMethod.FEED,
    )  # fmt: skip
    confidence = 1.0
    if item.published_at is None:
        item = item.model_copy(update={"published_at": dt.datetime.now(dt.UTC)})
        confidence = FALLBACK_PUBLISHED_CONFIDENCE
    stub = adapter.to_event_stub(item, RawDocRef(url=item.doc_url, content_hash=digest, mime=mime), view)
    values = stub.model_dump()
    values.update(source_id=source.id, raw_document_id=raw_id, content_hash=digest, excerpt=excerpt)
    if confidence < 1.0:
        values["published_at_confidence"] = confidence
    event_id = fetch_repo.insert_event_stub(session, values)
    if event_id is None:
        return False
    if light is not None:
        light(session, event_id, item, body or summary)
    return True


def _ingest_all(
    session: Session,
    source: Source,
    view: SourceView,
    adapter: SourceAdapter,
    client: PoliteClient,
    listed: list[ListingItem],
    data_dir: Path,
    report: FetchReport,
    light: LightHook | None = None,
) -> None:
    skip = [str(p) for p in source.config.get("skip_url_patterns", [])]  # e.g. Hindi paths (§4.3)
    items = [i for i in listed if not any(p in i.url or p in i.doc_url for p in skip)]
    if source.source_type in (SourceType.EDITORIAL, SourceType.COMMUNITY):
        items = _gated(session, items, report)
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
                created = _ingest_one(session, source, view, adapter, client, item, data_dir, light)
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
    light: LightHook | None = None,
) -> bool:
    """Download (or take the inline body), store, and insert the stub. ``True`` if an event was created."""
    if source.retention != RetentionPolicy.FULL:
        return _ingest_in_memory(session, source, view, adapter, client, item, light)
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
