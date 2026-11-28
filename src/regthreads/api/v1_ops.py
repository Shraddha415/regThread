"""`/api/v1` digests, sources, stats, review, source-run requests and `/feed.xml` (§7).

Reads are public. `POST` endpoints need `X-API-Key` (`v1_threads.require_write_key`: constant-time comparison,
401 when missing/wrong, refused when no key is configured).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from feedgen.feed import FeedGenerator
from pydantic import BaseModel, ConfigDict

from regthreads import features
from regthreads.api.errors import ApiError
from regthreads.api.v1 import EventDetail, _uuid, event_detail
from regthreads.api.v1_threads import require_write_key
from regthreads.config_loader import load_holidays
from regthreads.db.engine import session
from regthreads.db.models import ExtractionStatus
from regthreads.db.repo import digests as digests_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import events as events_repo
from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo import pipeline_state
from regthreads.db.repo import reviews as reviews_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.db.repo import stats as stats_repo
from regthreads.db.repo import threads as threads_repo
from regthreads.eval import metrics
from regthreads.health import staleness
from regthreads.ist import ist_midnight, to_ist_date
from regthreads.link import threads as threads_stage

router = APIRouter(prefix="/api/v1", tags=["ops"])


# --------------------------------------------------------------------------- digests
class DigestRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    digest_date: dt.date
    event_count: int
    sent_email_at: dt.datetime | None
    sent_telegram_at: dt.datetime | None


class DigestFull(BaseModel):
    digest_date: dt.date
    window_start: dt.datetime
    window_end: dt.datetime
    content_md: str
    content_html: str
    event_count: int


class DigestList(BaseModel):
    items: list[DigestRow]


@router.get("/digests", response_model=DigestList)
def list_digests() -> DigestList:
    with session() as s:
        return DigestList(items=[DigestRow.model_validate(d) for d in digests_repo.list_all(s)])


def _full(d: Any) -> DigestFull:
    return DigestFull(
        digest_date=d.digest_date, window_start=d.window_start, window_end=d.window_end,
        content_md=d.content_md, content_html=d.content_html, event_count=d.event_count,
    )  # fmt: skip


@router.get("/digests/latest", response_model=DigestFull)
def latest_digest() -> DigestFull:
    with session() as s:
        digest = digests_repo.latest(s)
        if digest is None:
            raise ApiError(404, "not_found", "No digest has been built yet.")
        return _full(digest)


@router.get("/digests/{day}", response_model=DigestFull)
def get_digest(day: str) -> DigestFull:
    try:
        parsed = dt.date.fromisoformat(day)
    except ValueError:
        raise ApiError(404, "not_found", "No digest for that date.") from None
    with session() as s:
        digest = digests_repo.by_date(s, parsed)
        if digest is None:
            raise ApiError(404, "not_found", "No digest for that date.")
        return _full(digest)


# --------------------------------------------------------------------------- sources
class SourceHealth(BaseModel):
    last_run_at: dt.datetime | None
    last_run_status: str | None
    last_success_at: dt.datetime | None
    last_new_item_at: dt.datetime | None
    items_new_24h: int
    consecutive_errors: int
    degraded_until: dt.datetime | None
    is_stale: bool
    stale_since: dt.datetime | None
    expected_max_gap_hours: int


class SourceRow(BaseModel):
    key: str
    name: str
    source_type: str
    issuer: str
    enabled: bool
    cadence_minutes: int
    health: SourceHealth


class SourceList(BaseModel):
    items: list[SourceRow]


def _health(s: Any, h: sources_repo.SourceHealth, now: dt.datetime) -> SourceHealth:
    status = staleness.evaluate(h, now, load_holidays().dates)  # the same §8.2 computation the health run uses
    return SourceHealth(
        last_run_at=h.last_run_at,
        last_run_status=h.last_status.value if h.last_status else None,
        last_success_at=h.last_success_at,
        last_new_item_at=h.last_new_item_at,
        items_new_24h=stats_repo.items_new_since(s, h.source, now - dt.timedelta(hours=24)),
        consecutive_errors=status.consecutive_errors,
        degraded_until=status.degraded_until,
        is_stale=status.stale,
        stale_since=status.stale_since,
        expected_max_gap_hours=h.source.expected_max_gap_hours,
    )


def _row(s: Any, h: sources_repo.SourceHealth, now: dt.datetime) -> SourceRow:
    src = h.source
    return SourceRow(
        key=src.key, name=src.name, source_type=src.source_type.value, issuer=src.issuer, enabled=src.enabled,
        cadence_minutes=src.cadence_minutes, health=_health(s, h, now),
    )  # fmt: skip


@router.get("/sources", response_model=SourceList)
def list_sources() -> SourceList:
    now = dt.datetime.now(dt.UTC)
    with session() as s:
        return SourceList(items=[_row(s, h, now) for h in sources_repo.list_with_health(s)])


@router.get("/sources/{key}/health", response_model=SourceHealth)
def source_health(key: str) -> SourceHealth:
    now = dt.datetime.now(dt.UTC)
    with session() as s:
        found = next((h for h in sources_repo.list_with_health(s) if h.source.key == key), None)
        if found is None:
            raise ApiError(404, "not_found", "No such source.")
        return _health(s, found, now)


class RunQueued(BaseModel):
    request_id: str
    fetch_run_id: int | None
    status: str


@router.post("/sources/{key}/run", response_model=RunQueued, status_code=202, dependencies=[Depends(require_write_key)])
def run_source(key: str) -> RunQueued:
    """§7: record an immediate-fetch request. The scheduler's 60-second poll picks it up; nothing is fetched here."""
    with session() as s:
        source = sources_repo.get_by_key(s, key)
        if source is None:
            raise ApiError(404, "not_found", "No such source.")
        if not source.enabled:
            raise ApiError(400, "source_disabled", "That source is switched off in config/sources.yaml.")
        return RunQueued(request_id=pipeline_state.queue_source_run(s, key), fetch_run_id=None, status="queued")


# --------------------------------------------------------------------------- stats
class Stats(BaseModel):
    events_total: int
    events_24h: int
    threads_open: int
    llm_spend_today_usd: float
    llm_spend_month_usd: float
    pending_extraction: int
    needs_review: int
    pending_references_open: int


@router.get("/stats", response_model=Stats)
def stats() -> Stats:
    now = dt.datetime.now(dt.UTC)
    today = to_ist_date(now)
    with session() as s:
        c = stats_repo.counts(s, now)
        return Stats(
            events_total=c.events_total, events_24h=c.events_24h, threads_open=c.threads_open,
            llm_spend_today_usd=llm_repo.spend_since(s, ist_midnight(today).astimezone(dt.UTC)),
            llm_spend_month_usd=llm_repo.spend_since(s, ist_midnight(today.replace(day=1)).astimezone(dt.UTC)),
            pending_extraction=c.pending_extraction, needs_review=c.needs_review,
            pending_references_open=c.pending_references_open,
        )  # fmt: skip


# --------------------------------------------------------------------------- feature switches
class FeatureRow(BaseModel):
    key: str
    label: str
    description: str
    enabled: bool


class FeatureList(BaseModel):
    items: list[FeatureRow]


class FeatureIn(BaseModel):
    enabled: bool


@router.get("/features", response_model=FeatureList)
def list_features() -> FeatureList:
    with session() as s:
        return FeatureList(
            items=[
                FeatureRow(key=f.key, label=f.label, description=f.description, enabled=on)
                for f, on in features.listing(s)
            ]
        )


@router.put("/features/{key}", response_model=FeatureRow, dependencies=[Depends(require_write_key)])
def set_feature(key: str, body: FeatureIn) -> FeatureRow:
    with session() as s:
        try:
            f = features.set_enabled(s, key, body.enabled)
        except features.UnknownFeature:
            raise ApiError(404, "not_found", "No such feature switch.") from None
        return FeatureRow(key=f.key, label=f.label, description=f.description, enabled=body.enabled)


# --------------------------------------------------------------------------- thread confirmation (§11.4)
class Confirmed(BaseModel):
    thread_id: str
    newly_confirmed: bool


@router.post("/threads/{thread_id}/confirm", response_model=Confirmed, dependencies=[Depends(require_write_key)])
def confirm_thread(thread_id: str) -> Confirmed:
    """A person has read this thread against its sources and found it correct; `threads backtest` counts these."""
    ident = _uuid(thread_id)
    with session() as s:
        if threads_repo.get(s, ident) is None:
            raise ApiError(404, "not_found", "No such thread.")
        return Confirmed(thread_id=str(ident), newly_confirmed=pipeline_state.confirm_thread(s, str(ident)))


# --------------------------------------------------------------------------- review
REVIEWABLE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)


class ReviewIn(BaseModel):
    fields: dict[str, Any]
    reviewer: str
    promote_to_gold: bool = False


@router.post("/events/{event_id}/review", response_model=EventDetail, dependencies=[Depends(require_write_key)])
def review_event(event_id: str, body: ReviewIn) -> EventDetail:
    ident = _uuid(event_id)
    if not body.reviewer.strip():
        raise ApiError(400, "invalid_parameter", "reviewer is required.")
    unknown = sorted(set(body.fields) - set(reviews_repo.FIELDS))
    if unknown:
        raise ApiError(
            400, "invalid_parameter", f"Unknown field(s): {', '.join(unknown)}", {"allowed": list(reviews_repo.FIELDS)}
        )
    with session() as s:
        event = events_repo.get(s, ident)
        if event is None:
            raise ApiError(404, "not_found", "No such event.")
        if event.extraction_status not in REVIEWABLE:
            raise ApiError(
                409, "not_extracted",
                f"This event is {event.extraction_status.value}: wait for extraction before reviewing it.",
            )  # fmt: skip
        vocab = {t.code for t in entity_types_repo.list_all(s)}
        for name in ("applies_to", "applies_to_exclusions"):
            bad = sorted(set(body.fields.get(name) or []) - vocab)
            if bad:
                raise ApiError(400, "invalid_parameter", f"{name}: unknown code(s) {', '.join(bad)}")
        try:
            for name, value in body.fields.items():  # validate every value before writing any
                reviews_repo.COERCE[name](value)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "invalid_parameter", f"A value is not valid: {exc}") from exc
        reviews_repo.apply_review(s, event, body.fields, body.reviewer.strip())
        threads_stage.recompute_for_event(s, event)  # the thread follows the corrected date or kind
        if body.promote_to_gold:
            reviews_repo.promote_to_gold(s, event, metrics.final_prediction(event), body.reviewer.strip())
        s.flush()
        s.refresh(event)
        return event_detail(s, event)


# --------------------------------------------------------------------------- Atom feed
feed_router = APIRouter()


@feed_router.get("/feed.xml")
def atom_feed(request: Request) -> Response:
    """Atom feed of the last 50 digest-eligible events (§7, F089: one entry per event, id = ``urn:uuid:<event id>``)."""
    with session() as s:
        if not features.is_enabled(s, "atom_feed"):
            raise ApiError(404, "not_found", "The feed is switched off.")
        base = str(request.base_url).rstrip("/")
        feed = FeedGenerator()
        feed.id(f"{base}/feed.xml")
        feed.title("RegThreads")
        feed.subtitle("Indian payments and lending regulation: what changed, and what it applies to")
        feed.link(href=f"{base}/feed.xml", rel="self")
        feed.link(href=base, rel="alternate")
        feed.updated(dt.datetime.now(dt.UTC))
        for event in events_repo.digest_eligible(s, 50):
            entry = feed.add_entry(order="append")
            entry.id(f"urn:uuid:{event.id}")
            entry.title(event.title)
            entry.link(href=f"{base}/events/{event.id}")
            entry.summary((event.summary or event.excerpt or event.title)[:1000])
            entry.updated(event.published_at)
            entry.category(term=event.issuer)
        xml = feed.atom_str(pretty=True)
    return Response(content=xml, media_type="application/atom+xml")
