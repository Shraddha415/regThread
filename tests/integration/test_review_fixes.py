"""Regression tests for the independent review's findings (with a database)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.api.app import create_app
from regthreads.db.models import Alert, AlertKind, Digest, Event, ExtractionStatus, SourceType, Vertical
from regthreads.digest import service
from regthreads.health import runner as health
from regthreads.settings import reset_settings_cache
from tests.integration.factories import make_event, make_source
from tests.llm_helpers import settings

pytestmark = pytest.mark.integration

DAY1 = dt.datetime(2026, 9, 24, 3, 0, tzinfo=dt.UTC)  # 08:30 IST
DAY2 = DAY1 + dt.timedelta(days=1)
DAY3 = DAY2 + dt.timedelta(days=1)
KEY = "test-key-0123456789"
AUTH = {"X-API-Key": KEY}


class Recorder:
    def __init__(self, fail_on: int | None = None) -> None:
        self.sent: list[str] = []
        self.calls = 0
        self.fail_on = fail_on

    def send(self, subject: str, markdown_text: str, html: str) -> None:
        self.calls += 1
        if self.fail_on == self.calls:
            raise OSError("down")
        self.sent.append(markdown_text)


def circular(s: Session, title: str, created: dt.datetime, status: ExtractionStatus, **kw: object) -> Event:
    source = make_source(s) if not s.execute(select(func.count()).select_from(Event)).scalar_one() else None
    if source is None:
        from regthreads.db.repo import sources as sources_repo

        source = sources_repo.get_by_key(s, "rbi_notifications")
    assert source is not None
    return make_event(
        s, source, title=title, created_at=created, status=status, relevance_score=kw.pop("relevance_score", 0.9),  # type: ignore[arg-type]
        verticals=[Vertical.PAYMENTS], **kw,  # type: ignore[arg-type]
    )  # fmt: skip


# --------------------------------------------------------------------------- 3. the digest never drops a document
def test_an_event_still_pending_at_digest_time_appears_in_the_next_digest_exactly_once(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        late = circular(s, "Circular that was still being read", DAY1 - dt.timedelta(hours=1), ExtractionStatus.PENDING,
                        relevance_score=0.0)  # fmt: skip
        first = service.run(s, now=DAY1)
        assert first.digest is not None and "still being read" not in first.digest.content_md
        late.extraction_status, late.relevance_score = ExtractionStatus.RULES_DONE, 0.9  # the pipeline caught up
        s.flush()
        second = service.run(s, now=DAY2)
        assert second.digest is not None and second.digest.content_md.count("still being read") == 1
        third = service.run(s, now=DAY3)
        assert third.digest is not None and "still being read" not in third.digest.content_md
        assert [d.event_count for d in s.execute(select(Digest).order_by(Digest.digest_date)).scalars()] == [0, 1, 0]


def test_an_unthreaded_official_document_is_shown_and_the_digest_works_with_threading_off(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "threading", False)
        circular(s, "Official circular without a thread", DAY1 - dt.timedelta(hours=2), ExtractionStatus.RULES_DONE)
        run = service.run(s, now=DAY1)
        assert run.digest is not None and run.digest.content_md.count("Official circular without a thread") == 1
        assert run.digest.event_count == 1
        assert service.run(s, now=DAY1).created is False  # a second run neither rebuilds nor re-records
        assert "Official circular without a thread" not in service.run(s, now=DAY2).digest.content_md  # type: ignore[union-attr]


def test_a_dry_run_does_not_use_up_a_document(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        circular(s, "Seen only in a preview", DAY1 - dt.timedelta(hours=2), ExtractionStatus.RULES_DONE)
        assert "Seen only in a preview" in service.preview(s, now=DAY1)
        assert "Seen only in a preview" in service.preview(s, now=DAY1)
        assert "Seen only in a preview" in service.run(s, now=DAY1).digest.content_md  # type: ignore[union-attr]


# --------------------------------------------------------------------------- 6. a multi-part send keeps its progress
def test_a_failure_on_a_later_telegram_part_does_not_resend_the_earlier_ones(
    clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("regthreads.digest.send.TELEGRAM_LIMIT", 300)
    chat = Recorder(fail_on=2)
    with Session(bind=clean_db) as s:
        for i in range(12):
            circular(s, f"Circular number {i} with a reasonably long title to fill the message", DAY1 - dt.timedelta(hours=2),
                     ExtractionStatus.RULES_DONE)  # fmt: skip
        first = service.run(s, now=DAY1, telegram_sender=chat)
        assert first.sent.channels["telegram"].startswith("failed") and chat.calls == 2 and len(chat.sent) == 1
        again = service.run(s, now=DAY1, telegram_sender=chat)
        assert again.sent.channels["telegram"] == "sent"
        text = "".join(chat.sent)
        assert text.count("Circular number 0 ") == 1 and text.count("Circular number 11 ") == 1  # nothing twice
        assert len(chat.sent) > 2


# --------------------------------------------------------------------------- 11. alerts are delivered with health off
def test_switching_off_the_health_checks_does_not_stop_pending_alerts_being_delivered(clean_db: Engine) -> None:
    mail = Recorder()
    with Session(bind=clean_db) as s:
        s.add(Alert(kind=AlertKind.MERGE_REFUSED, message="a merge was refused", fingerprint="merge_refused:x:2026-09-24"))
        s.flush()
        features.set_enabled(s, "health_checks", False)
        report = health.run(s, now=DAY1, settings=settings(), email_sender=mail)
        assert report.skipped and mail.sent and "merge was refused" in mail.sent[0]
        assert s.execute(select(Alert)).scalar_one().sent_at is not None


# --------------------------------------------------------------------------- 12. review needs an extracted event
@pytest.fixture
def client(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_KEY", KEY)
    reset_settings_cache()
    with TestClient(create_app()) as c:
        yield c
    reset_settings_cache()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (ExtractionStatus.PENDING, 409), (ExtractionStatus.FAILED, 409), (ExtractionStatus.SKIPPED, 409),
        (ExtractionStatus.RULES_DONE, 200), (ExtractionStatus.LLM_DONE, 200), (ExtractionStatus.REVIEWED, 200),
    ],
)  # fmt: skip
def test_only_an_extracted_event_can_be_reviewed(
    client: TestClient, clean_db: Engine, status: ExtractionStatus, code: int
) -> None:
    with Session(bind=clean_db) as s:
        event = circular(s, "To review", DAY1, status)
        s.commit()
        event_id = event.id
    body = {"fields": {"summary": "Corrected"}, "reviewer": "asha"}
    assert client.post(f"/api/v1/events/{event_id}/review", json=body, headers=AUTH).status_code == code
    with Session(bind=clean_db) as s:
        got = s.get(Event, event_id)
        assert got is not None and (got.extraction_status == status) == (code == 409 or status == ExtractionStatus.REVIEWED)
        _ = SourceType  # (imported for the factories' sake)
