"""Digest content (§8.1): which events, grouped how.

Window: the previous digest's ``window_end`` -> now (first run: the last 24 hours), measured on ``events.created_at``
- when *we* learned of a document - so a document ingested late is not lost between two windows. Eligible: ``relevance
>= 0.5`` and verticals not only ``other``; every event of a thread that has an eligible member in the window is shown
with it. Official fact documents are grouped by thread under *payments* then *lending* (a thread with both appears
once, under payments); drafts, company filings, news coverage and community chatter have their own sections.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import DocKind, Event, MemberRole, SourceType, Thread
from regthreads.db.repo import companies as companies_repo
from regthreads.db.repo import digests as repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import events as events_repo
from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.extract.rules import relevance
from regthreads.ist import ist_midnight, to_ist_date
from regthreads.link import threads as threading_

UPCOMING_DAYS = 30
FIRST_WINDOW = dt.timedelta(hours=24)
COMMUNITY_MAX = 5
#: A document that was still being read when an earlier digest closed is picked up by a later one, for this long.
CATCH_UP = dt.timedelta(days=3)


@dataclass
class MemberView:
    role: str
    event: Event


@dataclass
class ThreadView:
    id: uuid.UUID
    title: str
    issuers: list[str]
    current_effective_date: dt.date | None
    summary: str
    new_members: list[MemberView] = field(default_factory=list)
    verticals: list[str] = field(default_factory=list)


@dataclass
class ItemView:
    """One line of drafts / filings / coverage / chatter."""

    issuer: str
    title: str
    url: str
    summary: str
    company_name: str = ""
    subreddit: str = ""
    sentiment: str = ""
    is_rumour: bool = False
    event_id: uuid.UUID | None = None


@dataclass
class DigestData:
    date_ist: dt.date
    window_start: dt.datetime
    window_end: dt.datetime
    upcoming: list[Thread] = field(default_factory=list)
    threads_payments: list[ThreadView] = field(default_factory=list)
    threads_lending: list[ThreadView] = field(default_factory=list)
    unthreaded: list[ItemView] = field(default_factory=list)
    drafts: list[ItemView] = field(default_factory=list)
    filings: list[ItemView] = field(default_factory=list)
    editorial: list[ItemView] = field(default_factory=list)
    community: list[ItemView] = field(default_factory=list)
    pending: int = 0
    needs_review: int = 0
    stale_sources: list[str] = field(default_factory=list)
    spend_today: float = 0.0
    spend_month: float = 0.0
    labels: dict[str, str] = field(default_factory=dict)

    @property
    def n_threads(self) -> int:
        return len(self.threads_payments) + len(self.threads_lending)

    @property
    def n_events(self) -> int:
        shown = sum(len(t.new_members) for t in [*self.threads_payments, *self.threads_lending])
        lists = (self.unthreaded, self.drafts, self.filings, self.editorial, self.community)
        return shown + sum(len(x) for x in lists)

    @property
    def event_ids(self) -> list[uuid.UUID]:
        """Every event this digest shows, for the "already shown" record."""
        ids = [m.event.id for t in [*self.threads_payments, *self.threads_lending] for m in t.new_members]
        ids += [i.event_id for i in [*self.unthreaded, *self.drafts, *self.filings, *self.editorial, *self.community]
                if i.event_id is not None]
        return ids


def window_for(session: Session, day: dt.date, now: dt.datetime, hour: int) -> tuple[dt.datetime, dt.datetime]:
    """The window for the digest of IST ``day``. Normal runs: previous ``window_end`` -> now. An explicit past
    ``--date`` has no "previous digest", so it is the 24 hours ending at ``hour`` o'clock IST on that day."""
    if day < to_ist_date(now):
        end = ist_midnight(day).replace(hour=hour).astimezone(dt.UTC)
        return end - FIRST_WINDOW, end
    start = repo.previous_window_end(session)
    return (start if start is not None and start < now else now - FIRST_WINDOW), now


def _summary(event: Event) -> str:
    return (event.summary or event.excerpt or "").strip()


def stale_source_names(session: Session, now: dt.datetime) -> list[str]:
    """Enabled sources that have run but produced nothing new for longer than ``expected_max_gap_hours``
    (wall-clock hours; Phase 5's health stage adds business-hours and holidays)."""
    out = []
    for h in sources_repo.list_with_health(session):
        if not h.source.enabled or h.last_run_at is None:
            continue
        newest = h.last_new_item_at or h.last_run_at
        if now - newest > dt.timedelta(hours=h.source.expected_max_gap_hours):
            out.append(h.source.key)
    return sorted(out)


def build_data(session: Session, day: dt.date, start: dt.datetime, end: dt.datetime, *, now: dt.datetime) -> DigestData:
    gate = features.is_enabled(session, "relevance_gate")
    data = DigestData(date_ist=day, window_start=start, window_end=end)
    data.labels = {t.code: t.label for t in entity_types_repo.list_all(session)}

    # Not just `[start, end)`: an event still being read when the last digest closed has to be able to appear in a
    # later one, and one an earlier digest showed must not appear twice.
    catch_up = CATCH_UP if repo.latest(session) is not None else dt.timedelta(0)
    window = repo.events_for_digest(session, start - catch_up, end, repo.included_ids(session))

    def eligible(e: Event) -> bool:
        return relevance.is_digest_eligible(e.relevance_score, [v.value for v in e.verticals], gate_enabled=gate)

    facts = [e for e in window if e.is_fact_source and not threading_.is_attacher(e)]
    thread_ids = {e.thread_id for e in facts if e.thread_id and eligible(e)}
    threads = repo.threads_by_ids(session, thread_ids)
    roles = repo.member_roles(session, [e.id for e in facts])
    by_thread: dict[uuid.UUID, ThreadView] = {}
    for e in facts:
        if e.thread_id not in threads or e.doc_kind == DocKind.DRAFT:
            continue
        t = threads[e.thread_id]
        view = by_thread.get(t.id)
        if view is None:
            root = events_repo.get(session, t.root_event_id)
            view = by_thread[t.id] = ThreadView(
                id=t.id,
                title=t.title,
                issuers=list(t.issuers),
                current_effective_date=t.current_effective_date,
                summary=(t.summary or (_summary(root) if root else "")),
                verticals=[v.value for v in t.verticals],
            )
        view.new_members.append(MemberView(roles.get((t.id, e.id), MemberRole.RELATED.value), e))
    for view in sorted(by_thread.values(), key=lambda v: (v.new_members[0].event.published_at, str(v.id))):
        (data.threads_payments if "payments" in view.verticals else data.threads_lending).append(view)

    data.drafts = [
        ItemView(e.issuer, e.title, e.url, _summary(e), event_id=e.id)
        for e in facts
        if e.doc_kind == DocKind.DRAFT and eligible(e)
    ]
    # An official document with no thread yet (the thread stage has not reached it, or `threading` is off) is still
    # news: it is listed on its own rather than left out.
    data.unthreaded = [
        ItemView(e.issuer, e.title, e.url, _summary(e), event_id=e.id)
        for e in facts
        if e.thread_id is None and e.doc_kind != DocKind.DRAFT and eligible(e)
    ]
    filings = [e for e in window if threading_.is_attacher(e)]
    names = companies_repo.companies_of(session, [e.id for e in filings])
    for e in filings:
        filer = next((c.name for c, link in names.get(e.id, []) if link.relation == "filer"), e.issuer)
        data.filings.append(ItemView(e.issuer, e.title, e.url, _summary(e), company_name=filer, event_id=e.id))
    for e in window:
        if e.is_fact_source or not eligible(e):
            continue
        light = (e.extraction_meta or {}).get("light") or {}
        fetched = (e.extraction_meta or {}).get("fetch") or {}
        item = ItemView(
            e.issuer, e.title, e.url, _summary(e),
            subreddit=str(fetched.get("subreddit", "")),
            sentiment=str(light.get("sentiment", "")),
            is_rumour=bool(light.get("is_rumour", False)), event_id=e.id,
        )  # fmt: skip
        (data.community if e.source_type == SourceType.COMMUNITY else data.editorial).append(item)
    data.community = data.community[:COMMUNITY_MAX]

    today = to_ist_date(now)
    data.upcoming = repo.upcoming_threads(session, today, today + dt.timedelta(days=UPCOMING_DAYS))
    backlog = events_repo.backlog(session)
    data.pending, data.needs_review = backlog.awaiting_summary, backlog.needs_review
    data.stale_sources = stale_source_names(session, now)
    midnight = ist_midnight(today).astimezone(dt.UTC)
    data.spend_today = llm_repo.spend_since(session, midnight)
    data.spend_month = llm_repo.spend_since(session, ist_midnight(today.replace(day=1)).astimezone(dt.UTC))
    return data


def as_context(data: DigestData) -> dict[str, Any]:
    return {
        "date_ist": data.date_ist.isoformat(),
        "n_events": data.n_events,
        "n_threads": data.n_threads,
        "upcoming": data.upcoming,
        "threads_payments": data.threads_payments,
        "threads_lending": data.threads_lending,
        "unthreaded": data.unthreaded,
        "drafts": data.drafts,
        "filings": data.filings,
        "editorial": data.editorial,
        "community": data.community,
        "pending": data.pending,
        "needs_review": data.needs_review,
        "stale_sources": data.stale_sources,
        "spend_today": f"{data.spend_today:.2f}",
        "spend_month": f"{data.spend_month:.2f}",
        "labels": data.labels,
    }
