"""`digest run` / `digest --dry-run` (§8.1): build, store once per IST day, send, never duplicate."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import Digest
from regthreads.db.repo import digests as repo
from regthreads.digest import build, render, send
from regthreads.ist import to_ist_date
from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings
from regthreads.stage import StageReport

log = get_logger(__name__)


@dataclass
class DigestRun:
    stage: StageReport
    digest: Digest | None = None
    created: bool = False
    sent: send.SendReport = field(default_factory=send.SendReport)


def preview(
    session: Session, day: dt.date | None = None, *, now: dt.datetime | None = None, settings: Settings | None = None
) -> str:
    """``digest --dry-run``: the Markdown, built from the database, stored and sent nowhere."""
    settings = settings or get_settings()
    now = now or dt.datetime.now(dt.UTC)
    day = day or to_ist_date(now)
    start, end = build.window_for(session, day, now, settings.digest_hour_ist)
    return render.render_markdown(build.build_data(session, day, start, end, now=now))


def run(
    session: Session,
    *,
    day: dt.date | None = None,
    now: dt.datetime | None = None,
    settings: Settings | None = None,
    email_sender: send.Sender | None = None,
    telegram_sender: send.Sender | None = None,
) -> DigestRun:
    """Build and store today's digest unless it exists (``digest_date`` is UNIQUE, so a second run for the same IST
    day builds nothing), then deliver on every channel that has not yet sent. Idempotent."""
    settings = settings or get_settings()
    now = now or dt.datetime.now(dt.UTC)
    if not features.is_enabled(session, "digest"):
        log.info("digest.skipped", reason="feature 'digest' is switched off")
        return DigestRun(StageReport("digest", skipped=True))
    day = day or to_ist_date(now)
    existing = repo.by_date(session, day)
    created = False
    digest = existing
    if digest is None:
        start, end = build.window_for(session, day, now, settings.digest_hour_ist)
        data = build.build_data(session, day, start, end, now=now)
        md_text, html = render.render(data)
        digest = repo.insert_once(
            session,
            day=day,
            window_start=start,
            window_end=end,
            content_md=md_text,
            content_html=html,
            event_count=data.n_events,
        )
        created = digest is not None
        if created:
            repo.mark_included(session, data.event_ids, day)
        digest = digest or repo.by_date(session, day)
    assert digest is not None
    report = send.deliver(
        session, digest, settings, email_sender=email_sender, telegram_sender=telegram_sender, now=now
    )
    counts = {"built": int(created), "events": digest.event_count}
    return DigestRun(StageReport("digest", counts=counts), digest, created, report)
