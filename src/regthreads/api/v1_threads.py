"""`/api/v1` threads and links (§7): reads are public, writes need `X-API-Key`.

Write endpoints compare the header in constant time (`hmac.compare_digest`) with `settings.require_api_key()`.
A missing or wrong key is **401**; with no key configured the write endpoints are *refused*, never open.
"""

from __future__ import annotations

import base64
import datetime as dt
import hmac
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from regthreads.api.errors import ApiError
from regthreads.api.v1 import EventSummary, _bounds, _choice, summary_of
from regthreads.config_loader import load_linking
from regthreads.db.engine import session
from regthreads.db.models import LinkOrigin, LinkType, Thread, ThreadStatus, Vertical
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import events as events_repo
from regthreads.db.repo import links as links_repo
from regthreads.db.repo import threads as repo
from regthreads.link import threads as threading_
from regthreads.settings import ConfigError, get_settings

router = APIRouter(prefix="/api/v1", tags=["threads"])


# --------------------------------------------------------------------------- auth
def require_write_key(x_api_key: str | None = Header(default=None)) -> None:
    try:
        expected = get_settings().require_api_key()
    except ConfigError as exc:
        raise ApiError(
            401, "api_key_not_configured", "Write endpoints are disabled: no API key is configured."
        ) from exc
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise ApiError(401, "unauthorized", "A valid X-API-Key header is required.")


# --------------------------------------------------------------------------- schemas
class ThreadSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    status: str
    current_effective_date: dt.date | None
    member_count: int
    issuers: list[str]
    verticals: list[str]
    first_event_at: dt.datetime | None
    last_event_at: dt.datetime | None
    summary: str | None


class AttachedVia(BaseModel):
    link_type: str
    confidence: float


class MemberOut(BaseModel):
    event: EventSummary
    role: str
    confidence: float
    attached_via: AttachedVia | None
    sets_current_date: bool


class DateChange(BaseModel):
    date: dt.date
    set_by_event_id: uuid.UUID
    set_at: dt.datetime


class ThreadDetail(ThreadSummary):
    root: EventSummary
    members: list[MemberOut]
    effective_date_history: list[DateChange]


class ThreadPage(BaseModel):
    items: list[ThreadSummary]
    next_cursor: str | None


class LinkIn(BaseModel):
    src_event_id: uuid.UUID
    dst_event_id: uuid.UUID
    link_type: str
    confidence: float = Field(default=1.0)
    note: str | None = None


class LinkResult(BaseModel):
    id: int
    src_event_id: uuid.UUID
    dst_event_id: uuid.UUID
    link_type: str
    confidence: float
    origin: str
    evidence: dict[str, Any]


class SplitIn(BaseModel):
    event_ids: list[uuid.UUID]


def summary_of_thread(t: Thread) -> ThreadSummary:
    return ThreadSummary(
        id=t.id,
        title=t.title,
        status=t.status.value,
        current_effective_date=t.current_effective_date,
        member_count=t.member_count,
        issuers=list(t.issuers),
        verticals=[v.value for v in t.verticals],
        first_event_at=t.first_event_at,
        last_event_at=t.last_event_at,
        summary=t.summary,
    )


def detail_of(s: Any, t: Thread) -> ThreadDetail:
    rows = repo.members(s, t.id)
    root = next(e for _m, e, _l in rows if e.id == t.root_event_id)
    fact = [(m.role, e) for m, e, _l in rows if e.is_fact_source]
    _state, history = threading_.effective_fold(fact)
    return ThreadDetail(
        **summary_of_thread(t).model_dump(),
        root=summary_of(root),
        members=[
            MemberOut(
                event=summary_of(e),
                role=m.role.value,
                confidence=m.confidence,
                attached_via=AttachedVia(link_type=link.link_type.value, confidence=link.confidence) if link else None,
                sets_current_date=e.id == t.current_effective_date_source_event_id,
            )
            for m, e, link in rows
        ],
        effective_date_history=[DateChange(date=d, set_by_event_id=i, set_at=at) for d, i, at in history],
    )


def _cursor(t: Thread) -> str:
    return base64.urlsafe_b64encode(
        f"{t.last_event_at.isoformat() if t.last_event_at else ''}|{t.id}".encode()
    ).decode()


def _decode(value: str | None) -> tuple[dt.datetime, uuid.UUID] | None:
    if not value:
        return None
    try:
        stamp, ident = base64.urlsafe_b64decode(value.encode()).decode().split("|")
        return dt.datetime.fromisoformat(stamp), uuid.UUID(ident)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(400, "invalid_cursor", "The cursor is not valid; start again without it.") from exc


def _result(link: Any) -> LinkResult:
    return LinkResult(
        id=link.id,
        src_event_id=link.src_event_id,
        dst_event_id=link.dst_event_id,
        link_type=link.link_type.value,
        confidence=link.confidence,
        origin=link.origin.value,
        evidence=dict(link.evidence),
    )


# --------------------------------------------------------------------------- reads
@router.get("/threads", response_model=ThreadPage)
def list_threads(
    since: dt.date | None = None,
    until: dt.date | None = None,
    status: str | None = None,
    issuer: str | None = None,
    vertical: str | None = None,
    min_members: int = Query(1, ge=1),
    cursor: str | None = None,
    page_size: int = Query(50, ge=1, le=200),
) -> ThreadPage:
    before = _decode(cursor)
    start, end = _bounds(since, until)
    if status is not None:
        _choice([status], {m.value for m in ThreadStatus}, "status")
    if vertical is not None:
        _choice([vertical], {m.value for m in Vertical}, "vertical")
    with session() as s:
        f = repo.ThreadFilter(start, end, status, issuer, vertical, min_members)
        rows = repo.api_list(s, f, before=before, limit=page_size + 1)
        page = rows[:page_size]
        return ThreadPage(
            items=[summary_of_thread(t) for t in page], next_cursor=_cursor(page[-1]) if len(rows) > page_size else None
        )


@router.get("/threads/{thread_id}", response_model=ThreadDetail)
def get_thread(thread_id: str) -> ThreadDetail:
    with session() as s:
        t = repo.get(s, _thread_uuid(thread_id))
        if t is None:
            raise ApiError(404, "not_found", "No such thread.")
        return detail_of(s, t)


def _thread_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ApiError(404, "not_found", "No such thread.") from None


# --------------------------------------------------------------------------- writes
@router.post("/links", response_model=LinkResult, status_code=201, dependencies=[Depends(require_write_key)])
def create_link(body: LinkIn, response: Response) -> LinkResult:
    if body.src_event_id == body.dst_event_id:
        raise ApiError(400, "invalid_parameter", "src_event_id and dst_event_id must differ.")
    if body.link_type not in {m.value for m in LinkType}:
        raise ApiError(400, "invalid_parameter", f"Unknown link_type {body.link_type!r}.")
    if not 0.0 <= body.confidence <= 1.0:
        raise ApiError(400, "invalid_parameter", "confidence must be between 0 and 1.")
    with session() as s:
        src, dst = events_repo.get(s, body.src_event_id), events_repo.get(s, body.dst_event_id)
        if src is None or dst is None:
            raise ApiError(404, "not_found", "Both events must exist.")
        evidence: dict[str, Any] = {"note": body.note} if body.note else {}
        created = citations_repo.upsert_link(
            s, src.id, dst.id, LinkType(body.link_type), body.confidence, LinkOrigin.MANUAL, evidence
        )
        link = links_repo.get_link(s, src.id, dst.id, LinkType(body.link_type))
        assert link is not None
        cfg = load_linking()
        for event in sorted((src, dst), key=threading_.order_key):  # §7: thread assignment for both events
            threading_.assign(s, event, cfg)
        if not created:
            response.status_code = 200
        return _result(link)


@router.delete("/links/{link_id}", status_code=204, dependencies=[Depends(require_write_key)])
def delete_link(link_id: int) -> Response:
    with session() as s:
        link = links_repo.delete_link(s, link_id)
        if link is None:
            raise ApiError(404, "not_found", "No such link.")
        affected = {
            e.thread_id
            for e in (events_repo.get(s, link.src_event_id), events_repo.get(s, link.dst_event_id))
            if e and e.thread_id
        }
        if affected:  # §7: triggers `threads rebuild` for the affected thread(s)
            threading_.rebuild(s, thread_ids=affected)
    return Response(status_code=204)


@router.post(
    "/threads/{thread_id}/split",
    response_model=ThreadDetail,
    status_code=201,
    dependencies=[Depends(require_write_key)],
)
def split_thread(thread_id: str, body: SplitIn) -> ThreadDetail:
    with session() as s:
        ident = _thread_uuid(thread_id)
        if repo.get(s, ident) is None:
            raise ApiError(404, "not_found", "No such thread.")
        try:
            new = threading_.split(s, ident, body.event_ids)
        except threading_.SplitError as exc:
            raise ApiError(400, "invalid_parameter", str(exc)) from exc
        return detail_of(s, new)
