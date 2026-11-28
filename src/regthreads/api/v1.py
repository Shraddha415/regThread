"""`/api/v1` — the JSON API (§7). Phase 1 ships the event endpoints and full-text search.

Pagination is the §7 cursor on ``(published_at DESC, id DESC)``: ``next_cursor`` is the opaque base64 of
``published_at|id`` of the last item, ``null`` on the last page. ``q`` on `/events` is a plain full-text
*filter* that keeps the date order (finding F037); ranked search is `/search`, whose RRF fusion gains its
vector half in Phase 3. Dates in filters are IST calendar dates, converted to the half-open UTC interval
at the boundary (F053, `ist.py`).
"""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict

from regthreads.api.errors import ApiError
from regthreads.api.pages import covering_codes
from regthreads.db.engine import session
from regthreads.db.models import ChangeType, DocKind, Event, RetentionPolicy, SourceType, Vertical
from regthreads.db.repo import embeddings as embeddings_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import events as events_repo
from regthreads.embed import model as embed_model
from regthreads.ist import ist_day_bounds

router = APIRouter(prefix="/api/v1", tags=["events"])

DEFAULT_PAGE = 50
MAX_PAGE = 200


# --------------------------------------------------------------------------- schemas
class EventSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    issuer: str
    source_type: str
    doc_kind: str | None
    title: str
    url: str
    pdf_url: str | None
    published_at: dt.datetime
    effective_date: dt.date | None
    effective_date_kind: str
    effective_date_confidence: float
    change_type: str | None
    applies_to: list[str]
    verticals: list[str]
    relevance_score: float
    summary: str | None
    thread_id: uuid.UUID | None
    reference_number: str | None
    needs_review: bool


class LinkOut(BaseModel):
    direction: str
    link_type: str
    confidence: float
    origin: str
    evidence: dict[str, Any]
    other: EventSummary


class CompanyOut(BaseModel):
    key: str
    name: str
    relation: str
    confidence: float


class ThreadBrief(BaseModel):
    id: uuid.UUID
    title: str
    current_effective_date: dt.date | None
    member_count: int


class EventDetail(EventSummary):
    key_changes: list[Any]
    effective_dates: list[dict[str, Any]]
    applies_to_exclusions: list[str]
    applies_to_raw: str | None
    references_out: list[str]
    reference_aliases: list[str]
    extraction_meta: dict[str, Any]
    excerpt: str | None
    raw_text_url: str | None
    links: list[LinkOut]
    companies: list[CompanyOut]
    thread: ThreadBrief | None


class EventPage(BaseModel):
    items: list[EventSummary]
    next_cursor: str | None


class SearchHit(BaseModel):
    event: EventSummary
    score: float
    matched: str


class SearchPage(BaseModel):
    items: list[SearchHit]


def summary_of(e: Event) -> EventSummary:
    return EventSummary.model_validate(
        {
            "id": e.id,
            "issuer": e.issuer,
            "source_type": e.source_type.value,
            "doc_kind": e.doc_kind.value if e.doc_kind else None,
            "title": e.title,
            "url": e.url,
            "pdf_url": e.pdf_url,
            "published_at": e.published_at,
            "effective_date": e.effective_date,
            "effective_date_kind": e.effective_date_kind.value,
            "effective_date_confidence": e.effective_date_confidence,
            "change_type": e.change_type.value if e.change_type else None,
            "applies_to": list(e.applies_to),
            "verticals": [v.value for v in e.verticals],
            "relevance_score": e.relevance_score,
            "summary": e.summary,
            "thread_id": e.thread_id,
            "reference_number": e.reference_number,
            "needs_review": e.needs_review,
        }
    )


# --------------------------------------------------------------------------- helpers
def _encode(e: Event) -> str:
    return base64.urlsafe_b64encode(f"{e.published_at.isoformat()}|{e.id}".encode()).decode()


def _decode(value: str | None) -> tuple[dt.datetime, uuid.UUID] | None:
    if not value:
        return None
    try:
        stamp, ident = base64.urlsafe_b64decode(value.encode()).decode().split("|")
        when = dt.datetime.fromisoformat(stamp)
        if when.tzinfo is None:
            raise ValueError("cursor timestamp has no zone")
        return when, uuid.UUID(ident)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(400, "invalid_cursor", "The cursor is not valid; start again without it.") from exc


def _choice(values: list[str] | None, allowed: set[str], name: str) -> tuple[str, ...]:
    bad = sorted(set(values or []) - allowed)
    if bad:
        raise ApiError(
            400,
            "invalid_parameter",
            f"Unknown {name}: {', '.join(bad)}",
            {"parameter": name, "allowed": sorted(allowed)},
        )
    return tuple(dict.fromkeys(values or []))


def _bounds(since: dt.date | None, until: dt.date | None) -> tuple[dt.datetime | None, dt.datetime | None]:
    return (ist_day_bounds(since)[0] if since else None, ist_day_bounds(until)[1] if until else None)


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ApiError(404, "not_found", "No such event.") from None


# --------------------------------------------------------------------------- endpoints
@router.get("/events", response_model=EventPage)
def list_events(
    since: dt.date | None = None,
    until: dt.date | None = None,
    issuer: list[str] | None = Query(None),
    source_type: list[str] | None = Query(None),
    vertical: list[str] | None = Query(None),
    change_type: list[str] | None = Query(None),
    applies_to: list[str] | None = Query(None),
    doc_kind: list[str] | None = Query(None),
    thread_id: uuid.UUID | None = None,
    min_relevance: float = Query(0.0, ge=0.0, le=1.0),
    effective_from: dt.date | None = None,
    effective_to: dt.date | None = None,
    needs_review: bool | None = None,
    q: str = "",
    cursor: str | None = None,
    page_size: int = Query(DEFAULT_PAGE, ge=1, le=MAX_PAGE),
) -> EventPage:
    before = _decode(cursor)
    start, end = _bounds(since, until)
    with session() as s:
        vocab = {t.code: t for t in entity_types_repo.list_all(s)}
        codes = _choice(applies_to, set(vocab), "applies_to")
        flt = events_repo.ApiFilter(
            since=start,
            until=end,
            issuers=tuple(issuer or ()),
            source_types=_choice(source_type, {m.value for m in SourceType}, "source_type"),
            verticals=_choice(vertical, {m.value for m in Vertical}, "vertical"),
            change_types=_choice(change_type, {m.value for m in ChangeType}, "change_type"),
            doc_kinds=_choice(doc_kind, {m.value for m in DocKind}, "doc_kind"),
            applies=tuple((c, covering_codes(c, vocab)) for c in codes),
            thread_id=thread_id,
            min_relevance=min_relevance,
            effective_from=effective_from,
            effective_to=effective_to,
            needs_review=needs_review,
            q=q.strip(),
        )
        rows = events_repo.api_list(s, flt, before=before, limit=page_size + 1)
        page = rows[:page_size]
        return EventPage(
            items=[summary_of(e) for e in page],
            next_cursor=_encode(page[-1]) if len(rows) > page_size else None,
        )


@router.get("/events/{event_id}", response_model=EventDetail)
def get_event(event_id: str) -> EventDetail:
    ident = _uuid(event_id)
    with session() as s:
        e = events_repo.get(s, ident)
        if e is None:
            raise ApiError(404, "not_found", "No such event.")
        return event_detail(s, e)


def event_detail(s: Any, e: Event) -> EventDetail:
    """The §7 `EventDetail` for one event (also the response of the review endpoint)."""
    ident = e.id
    retained = events_repo.retention_and_text(s, ident)
    has_text = retained is not None and retained[0] == RetentionPolicy.FULL and bool(retained[1])
    thread = events_repo.thread_brief(s, e.thread_id)
    base = summary_of(e).model_dump()
    return EventDetail(
        **base,
        key_changes=list(e.key_changes),
        effective_dates=list(e.effective_dates),
        applies_to_exclusions=list(e.applies_to_exclusions),
        applies_to_raw=e.applies_to_raw,
        references_out=list(e.references_out),
        reference_aliases=list(e.reference_aliases),
        extraction_meta=dict(e.extraction_meta),
        excerpt=e.excerpt,
        raw_text_url=f"/api/v1/events/{e.id}/text" if has_text else None,
        links=[
            LinkOut(
                direction=direction,
                link_type=link.link_type.value,
                confidence=link.confidence,
                origin=link.origin.value,
                evidence=dict(link.evidence),
                other=summary_of(other),
            )
            for direction, link, other in events_repo.links_for(s, ident)
        ],
        companies=[
            CompanyOut(key=c.key, name=c.name, relation=ec.relation, confidence=ec.confidence)
            for c, ec in events_repo.companies_for(s, ident)
        ],
        thread=ThreadBrief(
            id=thread.id,
            title=thread.title,
            current_effective_date=thread.current_effective_date,
            member_count=thread.member_count,
        )
        if thread
        else None,
    )


@router.get("/events/{event_id}/text", response_class=PlainTextResponse)
def event_text(event_id: str) -> PlainTextResponse:
    """§7: the extracted text — only for full-retention sources, and only once it exists."""
    ident = _uuid(event_id)
    with session() as s:
        found = events_repo.retention_and_text(s, ident)
    if found is None or found[0] != RetentionPolicy.FULL or not found[1]:
        raise ApiError(404, "not_found", "No stored text for this event.")
    return PlainTextResponse(found[1], media_type="text/plain; charset=utf-8")


@router.get("/search", response_model=SearchPage)
def search(
    q: str = "",
    limit: int = Query(20, ge=1, le=100),
    since: dt.date | None = None,
    until: dt.date | None = None,
    vertical: list[str] | None = Query(None),
    issuer: list[str] | None = Query(None),
) -> SearchPage:
    if not q.strip():
        raise ApiError(400, "empty_query", "q is required and cannot be empty.")
    start, end = _bounds(since, until)
    verticals = _choice(vertical, {m.value for m in Vertical}, "vertical")
    with session() as s:
        vector = None
        if embeddings_repo.count(s) > 0 and (embedder := embed_model.query_embedder()) is not None:
            vector = embedder.embed_query(q.strip())  # the query side of the asymmetric model (V13)
        f = events_repo.ApiFilter(since=start, until=end, verticals=verticals, issuers=tuple(issuer or ()))
        hits = events_repo.hybrid_search(s, q.strip(), vector, f, limit=limit)
        # §7 / F073: Reciprocal Rank Fusion over the full-text and vector lists; keyword-only without embeddings.
        return SearchPage(items=[SearchHit(event=summary_of(h.event), score=h.score, matched=h.matched) for h in hits])
