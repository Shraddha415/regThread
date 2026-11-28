"""Server-rendered pages (§7 "UI pages"): Jinja2 + HTMX, served by the same process as the API.

The reader's question is "what changed, does it apply to us, and by when" (BLUEPRINT A-1), so the
briefing page is ordered the other way round: dates that bind first, then what was published. "Us" is
a set of entity-type codes kept in a cookie; nothing about the reader is stored server-side (NFR-7).

All queries go through `db/repo/*` (§13.4-1). Timestamps arrive in UTC and are rendered in
`settings.tz` (§13.4-10).
"""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from regthreads import __version__, features
from regthreads.config_loader import load_holidays
from regthreads.db.engine import session
from regthreads.db.models import ChangeType, DocKind, EffectiveDateKind, EntityType, Event, RunStatus, Thread, Vertical
from regthreads.db.repo import digests as digests_repo
from regthreads.db.repo import embeddings as embeddings_repo
from regthreads.db.repo import entity_types, events, llm, pipeline_state, reviews, sources, threads
from regthreads.db.repo.events import EventFilter
from regthreads.digest.render import body_html
from regthreads.embed import model as embed_model
from regthreads.health import staleness
from regthreads.settings import get_settings

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
router = APIRouter(include_in_schema=False)

#: Set by `scripts/dev_seed.py`. While present, every page says the documents are illustrative.
SAMPLE_KEY = "dev.seed"
PROFILE_COOKIE = "rt_as"
PAGE_SIZE = 30
#: How far ahead the timeline looks.
HORIZON_DAYS = 120
#: Circumference of the countdown dial's ring (r = 86 in a 190 viewBox).
RING = 540.35
#: §7: the pipeline is considered stalled when its last tick is older than this.
TICK_STALE_AFTER = dt.timedelta(minutes=60)

Profile = tuple[tuple[str, tuple[str, ...]], ...]


# --------------------------------------------------------------------------- pure helpers
def covering_codes(code: str, vocab: Mapping[str, EntityType]) -> tuple[str, ...]:
    """Every code that addresses ``code``: itself, its ancestors, and `RE_ALL` for RBI entities (§4.7)."""
    out: list[str] = []
    current: str | None = code
    while current and current in vocab and current not in out:
        out.append(current)
        current = vocab[current].parent_code
    if out and vocab[code].regulator == "RBI" and "RE_ALL" in vocab and "RE_ALL" not in out:
        out.append("RE_ALL")
    return tuple(out)


def addressed_to(applies_to: Iterable[str], exclusions: Iterable[str], profile: Profile) -> bool | None:
    """Does a document bind the reader? ``None`` when that cannot be said either way.

    Unknown is a real answer: no profile set, or a document whose addressee block was not extracted.
    Reporting those as "does not apply" would be the dangerous kind of wrong.
    """
    listed, excluded = set(applies_to), set(exclusions)
    if not profile or not listed:
        return None
    return any(code not in excluded and listed & set(covering) for code, covering in profile)


def due_phrase(days: int) -> str:
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days == -1:
        return "yesterday"
    return f"in {days} days" if days > 0 else f"{-days} days ago"


def ago(when: dt.datetime | None, now: dt.datetime) -> str:
    if when is None:
        return "never"
    seconds = max(0, int((now - when).total_seconds()))
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    if seconds < 172800:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"


def encode_cursor(event: Event) -> str:
    raw = f"{event.published_at.isoformat()}|{event.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(value: str | None) -> tuple[dt.datetime, uuid.UUID] | None:
    """§7: an undecodable cursor is a 400, never a silent first page."""
    if not value:
        return None
    try:
        stamp, ident = base64.urlsafe_b64decode(value.encode()).decode().split("|")
        return dt.datetime.fromisoformat(stamp), uuid.UUID(ident)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="That page link is not valid any more.") from exc


def humanize(value: object) -> str:
    """`master_direction` -> `Master direction`."""
    text = getattr(value, "value", value)
    return str(text).replace("_", " ").capitalize()


def effective_phrase(event: Event, tz: ZoneInfo) -> str | None:
    """One line saying when a document bites, or ``None`` when the question does not arise."""
    kind = event.effective_date_kind
    if kind is EffectiveDateKind.NOT_APPLICABLE:
        return None
    if kind is EffectiveDateKind.IMMEDIATE:
        return f"In force since {_fmt_date(event.published_at.astimezone(tz).date())}"
    if event.effective_date is None:
        return "No effective date found"
    if event.doc_kind is DocKind.DRAFT:
        # A consultation deadline is not an obligation; calling it "effective" would be wrong.
        return f"Comments close {_fmt_date(event.effective_date)}"
    extra = len(event.effective_dates) - 1
    suffix = f", first of {extra + 1} dates" if kind is EffectiveDateKind.PHASED and extra > 0 else ""
    return f"Effective {_fmt_date(event.effective_date)}{suffix}"


def phase_note(event: Event) -> dict[str, Any] | None:
    """For a phased document: what the headline date covers, and the dates that follow it.

    The headline `effective_date` is only the *first* phase (§5.2 rule 5), and the phase that binds the
    reader may be a later one. The scope text is free-form, so it cannot be matched to the reader's
    entity types; the honest thing is to show whose date this is and that others exist.
    """
    if event.effective_date_kind is not EffectiveDateKind.PHASED or len(event.effective_dates) < 2:
        return None
    phases: list[tuple[dt.date, str]] = []
    for item in event.effective_dates:
        try:
            phases.append((dt.date.fromisoformat(str(item.get("date"))), str(item.get("scope") or "")))
        except ValueError:
            continue
    phases.sort()
    head = event.effective_date
    return {
        "scope": next((scope for day, scope in phases if day == head), ""),
        "total": len(phases),
        "all": phases,
        "later": [(day, scope) for day, scope in phases if head and day > head],
    }


def _fmt_date(value: dt.date) -> str:
    return f"{value.day} {value:%b %Y}"


def horizon_pos(days: int) -> float:
    """Where a date sits on the timeline, as a percentage of its width.

    Not linear: near dates are what the reader acts on and they cluster, so the first weeks get more
    room. Month ticks use the same function, which keeps the scale honest.
    """
    return round(min(98.0, max(2.4, float((max(0, days) / HORIZON_DAYS) ** 0.68) * 100)), 2)


def month_ticks(today: dt.date) -> list[tuple[dt.date, float]]:
    """The first of each month inside the timeline, with its position."""
    out: list[tuple[dt.date, float]] = []
    year, month = today.year, today.month
    while True:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        first = dt.date(year, month, 1)
        if (first - today).days > HORIZON_DAYS:
            return out
        out.append((first, horizon_pos((first - today).days)))


def todo_line(event: Event) -> str | None:
    """One sentence on what a document asks for: its first key change, else the start of its summary."""
    if event.key_changes:
        return str(event.key_changes[0])
    if not event.summary:
        return None
    return event.summary.split(". ")[0].rstrip(".") + "."


def kind_word(event: Event) -> str:
    """What sort of thing a document is, in the reader's words rather than the schema's."""
    if not event.is_fact_source:
        return "News"
    if event.doc_kind is DocKind.DRAFT:
        return "Open for comments"
    if event.needs_review and event.effective_date is None:
        return "No date yet"
    words = {
        ChangeType.NEW: "New rule",
        ChangeType.AMENDMENT: "Change to a rule",
        ChangeType.EXTENSION: "Deadline moved",
        ChangeType.WITHDRAWAL: "Withdrawn",
        ChangeType.CLARIFICATION: "Clarification",
    }
    return (
        words.get(event.change_type, humanize(event.doc_kind or "notice"))
        if event.change_type
        else humanize(event.doc_kind or "notice")
    )


# --------------------------------------------------------------------------- request plumbing
templates.env.filters.update(
    humanize=humanize,
    fmt_date=_fmt_date,
    due_phrase=due_phrase,
)


def search_ids(s: Any, q: str) -> tuple[uuid.UUID, ...]:
    """The vector half of the hybrid search (§7), or nothing when there are no embeddings or no model, in which
    case the UI search is keyword-only exactly as before."""
    if len(q.strip()) < 2 or embeddings_repo.count(s) == 0:
        return ()
    embedder = embed_model.query_embedder()
    if embedder is None:
        return ()
    return events.vector_ids_for_ui(s, embedder.embed_query(q.strip()))


def _tz() -> ZoneInfo:
    return ZoneInfo(get_settings().tz)


def _profile(request: Request, vocab: Mapping[str, EntityType]) -> Profile:
    raw = request.cookies.get(PROFILE_COOKIE, "")
    codes = [c for c in dict.fromkeys(raw.split(".")) if c in vocab]
    return tuple((c, covering_codes(c, vocab)) for c in codes)


def _monitor(s: Any, now: dt.datetime, tz: ZoneInfo) -> dict[str, Any]:
    """Is the monitor itself alive? "Nothing new" and "not watching" must not look the same."""
    health = sources.list_with_health(s)
    enabled = [h for h in health if h.source.enabled]
    failing = [h for h in enabled if h.last_status is RunStatus.ERROR]
    last_ok = max((h.last_success_at for h in enabled if h.last_success_at), default=None)
    last_tick = pipeline_state.get_updated_at(s, pipeline_state.TICK_KEY)
    midnight = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    settings = get_settings()

    if last_ok is None:
        state, headline = "idle", "Not fetching yet"
    elif last_tick is not None and now - last_tick > TICK_STALE_AFTER:
        state, headline = "attention", "Pipeline stalled"
    elif failing:
        state, headline = "attention", f"{len(failing)} {'source' if len(failing) == 1 else 'sources'} failing"
    else:
        state, headline = "ok", "Watching"
    return {
        "state": state,
        "headline": headline,
        "enabled": len(enabled),
        "total": len(health),
        "failing": failing,
        "last_ok": ago(last_ok, now),
        "last_tick": ago(last_tick, now),
        "tick_stale": last_tick is not None and now - last_tick > TICK_STALE_AFTER,
        "backlog": events.backlog(s),
        "spend_today": llm.spend_since(s, midnight),
        "budget": settings.llm_daily_budget_usd,
    }


def _base(request: Request, s: Any, now: dt.datetime, tz: ZoneInfo) -> dict[str, Any]:
    vocab = {t.code: t for t in entity_types.list_all(s)}
    profile = _profile(request, vocab)
    return {
        "version": __version__,
        "today": now.astimezone(tz).date(),
        "vocab": vocab,
        # RBI first: it is where most readers find themselves. RE_ALL is an addressee, not an identity.
        "vocab_groups": [
            (
                reg,
                sorted((t for t in vocab.values() if t.regulator == reg and t.code != "RE_ALL"), key=lambda t: t.label),
            )
            for reg in sorted({t.regulator for t in vocab.values()}, key=lambda r: (r != "RBI", r))
        ],
        "profile": profile,
        "profile_codes": [code for code, _ in profile],
        "sample": pipeline_state.get(s, SAMPLE_KEY) is not None,
        "monitor": _monitor(s, now, tz),
        "tour_on": features.is_enabled(s, "guided_tour"),
        "here": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
    }


def _row(event: Event, thread: Thread | None, profile: Profile, tz: ZoneInfo) -> dict[str, Any]:
    # The root's own date is history once a later document in the thread has moved it (§6.6).
    current = thread.current_effective_date if thread else None
    superseded = (
        current
        if thread and event.id == thread.root_event_id and event.effective_date and current != event.effective_date
        else None
    )
    return {
        "e": event,
        "thread": thread,
        "is_draft": event.doc_kind is DocKind.DRAFT,
        "todo": todo_line(event),
        "kind_word": kind_word(event),
        "phase": phase_note(event),
        "superseded_by": superseded,
        "addressed": addressed_to(event.applies_to, event.applies_to_exclusions, profile),
        "effective": effective_phrase(event, tz),
        "published": event.published_at.astimezone(tz),
    }


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="No such page.") from exc


# --------------------------------------------------------------------------- pages
@router.get("/", response_class=HTMLResponse)
def briefing(request: Request) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    params = request.query_params
    q = params.get("q", "").strip()[:200]
    verticals = tuple(v for v in params.getlist("vertical") if v in {m.value for m in Vertical})
    changes = tuple(c for c in params.getlist("change") if c in {m.value for m in ChangeType})
    review = params.get("review") == "1"
    before = decode_cursor(params.get("cursor"))

    with session() as s:
        ctx = _base(request, s, now, tz)
        profile: Profile = ctx["profile"]
        today: dt.date = ctx["today"]
        known_issuers = events.issuers(s)
        issuers = tuple(i for i in params.getlist("issuer") if i in known_issuers)
        mine = params.get("mine") == "1" and bool(profile)
        needle = q.lower()
        vocab: Mapping[str, EntityType] = ctx["vocab"]
        f = EventFilter(
            verticals=verticals,
            issuers=issuers,
            change_types=changes,
            applies=profile if mine else (),
            q=q,
            # "NBFC" or "payment aggregator" should find what is addressed to them, not only titles.
            q_codes=tuple(
                code
                for code, t in vocab.items()
                if len(needle) >= 2 and (needle == code.lower() or needle in t.label.lower() or needle in t.aliases)
            ),
            needs_review=review,
            q_ids=search_ids(s, q),
        )

        horizon = today + dt.timedelta(days=HORIZON_DAYS)
        due_rows = []
        for event, thread, root_date in events.deadlines(s, f, start=today, end=horizon):
            assert event.effective_date is not None  # the query filters on it
            row = _row(event, thread, profile, tz)
            days = (event.effective_date - today).days
            row.update(
                days=days,
                moved_from=root_date if root_date and root_date != event.effective_date else None,
                pos=horizon_pos(days),
                # Peach is soon, teal is later, outlined is a consultation, grey is not for this reader.
                tone="off"
                if row["addressed"] is False
                else "soft"
                if row["is_draft"]
                else "soon"
                if days <= 30
                else "later",
            )
            due_rows.append(row)

        # The dial shows one date: the reader's pick from the timeline, else the first that binds them.
        pick = params.get("pick", "")
        chosen = (
            next((r for r in due_rows if str(r["e"].id) == pick), None)
            or next((r for r in due_rows if r["addressed"] is not False and not r["is_draft"]), None)
            or (due_rows[0] if due_rows else None)
        )

        page = events.list_recent(s, f, before=before, limit=PAGE_SIZE + 1)
        more = len(page) > PAGE_SIZE
        page = page[:PAGE_SIZE]
        thread_map = threads.by_ids(s, {e.thread_id for e in page if e.thread_id})
        groups: list[tuple[dt.date, list[dict[str, Any]]]] = []
        for event in page:
            row = _row(event, thread_map.get(event.thread_id) if event.thread_id else None, profile, tz)
            day = row["published"].date()
            if not groups or groups[-1][0] != day:
                groups.append((day, []))
            groups[-1][1].append(row)

        filtered = bool(q or verticals or issuers or changes or mine or review)
        soon = [r for r in due_rows if r["days"] <= 30]
        binding = [r for r in due_rows if not r["is_draft"] and r["addressed"] is not False]
        ctx.update(
            ticks=month_ticks(today),
            chosen=chosen,
            chosen_ring=round(RING * (1 - max(0.04, (HORIZON_DAYS - chosen["days"]) / HORIZON_DAYS)), 1)
            if chosen
            else RING,
            # Every other query parameter, so choosing a date on the timeline keeps the filters.
            keep=urlencode([(k, v) for k, v in params.multi_items() if k not in ("pick", "cursor")]),
            feed=[r for _, rows in groups for r in rows][:6] if before is None else [],
            due_later=sum(1 for r in binding if r["days"] > 30),
            due_rows=due_rows,
            undated=[_row(e, None, profile, tz) for e in events.undated(s, f)],
            due_soon=sum(1 for r in soon if not r["is_draft"]),
            due_mine=sum(1 for r in soon if not r["is_draft"] and r["addressed"]),
            consultations=sum(1 for r in soon if r["is_draft"]),
            horizon=horizon,
            groups=groups,
            next_cursor=encode_cursor(page[-1]) if more else None,
            is_older_page=before is not None,
            filtered=filtered,
            f={"q": q, "verticals": verticals, "issuers": issuers, "changes": changes, "mine": mine, "review": review},
            issuer_options=known_issuers,
            change_options=[m.value for m in ChangeType],
            archive_empty=ctx["monitor"]["backlog"].total == 0,
        )
        return templates.TemplateResponse(request, "index.html", ctx)


@router.get("/events/{event_id}", response_class=HTMLResponse)
def event_page(request: Request, event_id: str) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        event = events.get(s, _uuid(event_id))
        if event is None:
            raise HTTPException(status_code=404, detail="That document is not in the archive.")
        ctx = _base(request, s, now, tz)
        thread = threads.get(s, event.thread_id) if event.thread_id else None
        ctx.update(_row(event, thread, ctx["profile"], tz))
        ctx["current"] = ctx["superseded_by"] or event.effective_date
        ctx["days"] = (ctx["current"] - ctx["today"]).days if ctx["current"] else None
        return templates.TemplateResponse(request, "event.html", ctx)


@router.get("/threads/{thread_id}", response_class=HTMLResponse)
def thread_page(request: Request, thread_id: str) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        thread = threads.get(s, _uuid(thread_id))
        if thread is None:
            raise HTTPException(status_code=404, detail="That thread is not in the archive.")
        ctx = _base(request, s, now, tz)
        timeline = []
        root_date = None
        for member, event, link in threads.members(s, thread.id):
            row = _row(event, None, ctx["profile"], tz)
            row.update(role=member.role, link=link, sets_date=event.id == thread.current_effective_date_source_event_id)
            if event.id == thread.root_event_id:
                root_date = event.effective_date
            timeline.append(row)
        current = thread.current_effective_date
        ctx.update(
            thread=thread,
            timeline=timeline,
            days=(current - ctx["today"]).days if current else None,
            moved_from=root_date if root_date and current and root_date != current else None,
            addressed=next((r["addressed"] for r in timeline if r["sets_date"]), None),
        )
        return templates.TemplateResponse(request, "thread.html", ctx)


@router.get("/sources", response_class=HTMLResponse)
def sources_page(request: Request) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        ctx = _base(request, s, now, tz)
        holidays = load_holidays().dates
        rows = [
            {
                "h": h,
                "st": (st := staleness.evaluate(h, now, holidays)),
                "since": st.stale_since.astimezone(tz).strftime("%-d %b, %H:%M") if st.stale_since else None,
                "until": st.degraded_until.astimezone(tz).strftime("%-d %b, %H:%M") if st.degraded_until else None,
                "ran": ago(h.last_run_at, now),
                "new": ago(h.last_new_item_at, now),
                "state": (
                    "off"
                    if not h.source.enabled
                    else "error"
                    if h.last_status is RunStatus.ERROR
                    else "idle"
                    if h.last_run_at is None
                    else "ok"
                ),
            }
            for h in sources.list_with_health(s)
        ]
        ctx.update(rows=rows)
        return templates.TemplateResponse(request, "sources.html", ctx)


# --------------------------------------------------------------------------- digests, review, settings
@router.get("/digests", response_class=HTMLResponse)
def digests_page(request: Request) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        ctx = _base(request, s, now, tz)
        ctx.update(rows=digests_repo.list_all(s), hour=get_settings().digest_hour_ist)
        return templates.TemplateResponse(request, "digests.html", ctx)


@router.get("/digests/{day}", response_class=HTMLResponse)
def digest_page(request: Request, day: str) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    try:
        parsed = dt.date.fromisoformat(day)
    except ValueError:
        raise HTTPException(404, "No digest for that date.") from None
    with session() as s:
        digest = digests_repo.by_date(s, parsed)
        if digest is None:
            raise HTTPException(404, "No digest for that date.")
        ctx = _base(request, s, now, tz)
        stamp = "%-d %b, %H:%M"
        ctx.update(
            digest=digest,
            body=body_html(digest.content_md),
            start=digest.window_start.astimezone(tz).strftime(stamp),
            end=digest.window_end.astimezone(tz).strftime(stamp),
        )
        return templates.TemplateResponse(request, "digest.html", ctx)


def _why_flagged(event: Event) -> str:
    return event.review_reason or "The machine marked this item as uncertain."


@router.get("/review", response_class=HTMLResponse)
def review_page(request: Request) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        ctx = _base(request, s, now, tz)
        rows = [
            {
                "id": e.id,
                "title": e.title,
                "issuer": e.issuer,
                "published": e.published_at.astimezone(tz).strftime("%-d %b %Y"),
                "ref": e.reference_number,
                "why": _why_flagged(e),
                "effective_date": e.effective_date.isoformat() if e.effective_date else "",
                "applies_to": ", ".join(e.applies_to or []),
                "change_type": e.change_type.value if e.change_type else "",
                "summary": e.summary or "",
            }
            for e in reviews.review_queue(s)
        ]
        kinds = [("", "Not set")] + [(m.value, humanize(m.value)) for m in ChangeType]
        ctx.update(
            rows=rows,
            kinds=kinds,
            codes=[(t.code, t.label) for t in ctx["vocab"].values()],
            key_configured=bool(get_settings().api_key.get_secret_value()),
        )
        return templates.TemplateResponse(request, "review.html", ctx)


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    tz, now = _tz(), dt.datetime.now(dt.UTC)
    with session() as s:
        ctx = _base(request, s, now, tz)
        ctx.update(
            groups=features.grouped(s),
            sources=[
                {
                    "key": h.source.key,
                    "name": h.source.name,
                    "kind": humanize(h.source.source_type),
                    "enabled": h.source.enabled,
                }
                for h in sources.list_with_health(s)
            ],
            key_configured=bool(get_settings().api_key.get_secret_value()),
        )
        return templates.TemplateResponse(request, "settings.html", ctx)


@router.post("/profile")
async def set_profile(request: Request) -> RedirectResponse:
    """Remember which entity types the reader's company is regulated as. A cookie, nothing more."""
    form = await request.form()
    codes = [str(c) for c in form.getlist("as") if str(c).replace("_", "").isalnum()][:20]
    if form.get("clear"):
        codes = []
    target = str(form.get("next") or "/")
    if not target.startswith("/") or target.startswith("//"):
        target = "/"  # never redirect off-site
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(PROFILE_COOKIE, ".".join(codes), max_age=60 * 60 * 24 * 365, samesite="lax", httponly=True)
    return response


def shell_context(request: Request) -> dict[str, Any]:
    """The page chrome for an error page, or nothing at all if the database is the thing that failed."""
    try:
        with session() as s:
            return _base(request, s, dt.datetime.now(dt.UTC), _tz())
    except Exception:
        return {}
