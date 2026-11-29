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


# --------------------------------------------------------------------------- 10. the identity re-key never deletes a processed duplicate
def _pair(s: Session, other_status: ExtractionStatus, other_older: bool) -> tuple[Event, Event]:
    source = make_source(s)
    first = make_event(
        s, source, title="first copy", created_at=DAY1,
        status=other_status if other_older else ExtractionStatus.PENDING,
    )  # fmt: skip
    second = make_event(
        s, source, title="second copy", created_at=DAY2,
        status=ExtractionStatus.PENDING if other_older else other_status,
    )  # fmt: skip
    other, mine = (first, second) if other_older else (second, first)
    other.dedup_key = "RBI:RBI/2026-27/1"
    other.reference_number = "RBI/2026-27/1"
    s.flush()
    return other, mine


@pytest.mark.parametrize("older", [True, False])
@pytest.mark.parametrize("status", [ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE])
def test_an_already_processed_duplicate_survives_whatever_its_age(
    clean_db: Engine, status: ExtractionStatus, older: bool
) -> None:
    from regthreads.db.repo import extraction as repo

    with Session(bind=clean_db) as s:
        other, mine = _pair(s, status, older)
        outcome = repo.apply_identity(s, mine, reference_number="RBI/2026-27/1", aliases=[])
        assert outcome.status == "dropped" and outcome.survivor_id == other.id
        assert s.get(Event, other.id) is not None and s.get(Event, mine.id) is None


def test_a_processed_duplicate_that_is_a_thread_root_does_not_wedge_the_new_event(clean_db: Engine) -> None:
    from regthreads.db.repo import extraction as repo
    from regthreads.link import threads as th

    with Session(bind=clean_db) as s:
        other, mine = _pair(s, ExtractionStatus.RULES_DONE, other_older=False)  # the processed one is the NEWER row
        th.run(s)  # it roots a thread
        assert other.thread_id is not None
        outcome = repo.apply_identity(s, mine, reference_number="RBI/2026-27/1", aliases=[])  # used to raise an FK error
        assert outcome.status == "dropped" and s.get(Event, other.id) is not None


def test_two_pending_duplicates_still_keep_the_older_one(clean_db: Engine) -> None:
    from regthreads.db.repo import extraction as repo

    with Session(bind=clean_db) as s:
        old, new = _pair(s, ExtractionStatus.PENDING, other_older=True)
        assert repo.apply_identity(s, new, reference_number="RBI/2026-27/1", aliases=[]).status == "dropped"
        assert s.get(Event, old.id) is not None


# --------------------------------------------------------------------------- 13. a failed call is still billed
def test_a_failed_llm_call_is_charged_its_estimate_under_its_own_cost_source(synced_db: Engine) -> None:
    from regthreads.db.models import LlmCall
    from regthreads.db.repo import llm as llm_repo
    from regthreads.extract.llm import runner
    from tests.integration.test_llm_stage import events
    from tests.llm_helpers import FakeLlm, NotJson, ProviderDown

    with Session(bind=synced_db) as s:
        events(s, 2)
        (planned, *_) = runner.plan(s, settings(), 1)
        for failure in (ProviderDown(), NotJson()):
            runner.run(s, settings=settings(), caller=FakeLlm(failure), limit=1)
        calls = list(s.execute(select(LlmCall).order_by(LlmCall.id)).scalars())
        assert [c.status for c in calls][:2] == ["error", "schema_invalid"]
        for call in calls[:2]:
            assert call.cost_source == "estimate" and float(call.cost_usd) > 0
        assert float(calls[0].cost_usd) == pytest.approx(planned.estimate_usd)
        assert llm_repo.spend_since(s, DAY1 - dt.timedelta(days=3650)) > float(calls[0].cost_usd)


def test_a_failed_light_call_is_charged_too(clean_db: Engine) -> None:
    from regthreads.db.models import LlmCall
    from regthreads.extract.llm import light
    from regthreads.extract.llm.client import LlmError
    from tests.llm_helpers import FakeLlm

    ctx = light.make_context(settings(), FakeLlm(LlmError("down")))
    assert ctx is not None
    with Session(bind=clean_db) as s:
        event = make_event(s, make_source(s))
        with pytest.raises(LlmError):
            light.run_one(s, ctx, event.id, "title", "summary", "text")
        call = s.execute(select(LlmCall)).scalar_one()
        assert call.status == "error" and call.cost_source == "estimate" and float(call.cost_usd) > 0


# --------------------------------------------------------------------------- 7. a thread follows its members' fields
def _threaded(s: Session) -> Event:
    from regthreads.db.models import EffectiveDateKind
    from regthreads.link import threads as th

    source = make_source(s)
    event = make_event(
        s, source, title="Root circular", status=ExtractionStatus.RULES_DONE, published_at=dt.datetime.now(dt.UTC),
        effective_date=dt.date(2027, 1, 1), effective_date_kind=EffectiveDateKind.EXPLICIT,
    )  # fmt: skip
    th.run(s)
    s.refresh(event)
    assert event.thread_id is not None
    return event


def test_a_reviewers_date_correction_reaches_the_thread(client: TestClient, clean_db: Engine) -> None:
    from regthreads.db.models import Thread

    with Session(bind=clean_db) as s:
        event = _threaded(s)
        thread_id, event_id = event.thread_id, event.id
        assert s.get(Thread, thread_id).current_effective_date == dt.date(2027, 1, 1)  # type: ignore[union-attr]
        s.commit()
    body = {"fields": {"effective_date": "2027-06-30"}, "reviewer": "asha"}
    assert client.post(f"/api/v1/events/{event_id}/review", json=body, headers=AUTH).status_code == 200
    with Session(bind=clean_db) as s:
        assert s.get(Thread, thread_id).current_effective_date == dt.date(2027, 6, 30)  # type: ignore[union-attr]


def test_a_re_extraction_reaches_the_thread(synced_db: Engine) -> None:
    from regthreads.db.models import Thread
    from regthreads.extract.llm import runner
    from regthreads.link import threads as th
    from tests.integration.test_llm_stage import events
    from tests.llm_helpers import FakeLlm

    with Session(bind=synced_db) as s:
        (event,) = events(s, 1)
        th.run(s)
        s.refresh(event)
        thread = s.get(Thread, event.thread_id)
        assert thread is not None and thread.current_effective_date is None
        runner.run(s, settings=settings(), caller=FakeLlm())  # the model reads the date: 2027-04-01
        s.refresh(thread)
        assert thread.current_effective_date == dt.date(2027, 4, 1)


def test_a_daily_refresh_settles_a_thread_that_went_quiet(clean_db: Engine) -> None:
    from regthreads import scheduler
    from regthreads.db.models import Thread, ThreadStatus
    from regthreads.link import threads as th

    today = dt.datetime.now(dt.UTC).date()
    with Session(bind=clean_db) as s:
        event = _threaded(s)
        thread = s.get(Thread, event.thread_id)
        assert thread is not None and thread.status == ThreadStatus.OPEN
        th.refresh_open(s, today=today)  # nothing is due yet
        s.refresh(thread)
        assert thread.status == ThreadStatus.OPEN
        th.refresh_open(s, today=today + dt.timedelta(days=400))
        s.refresh(thread)
        assert thread.status == ThreadStatus.SETTLED
    assert "thread_refresh" in {j.id for j in scheduler.build_scheduler().get_jobs()}


def test_the_rules_stage_snapshots_its_values_and_the_llm_stage_reads_them_back(synced_db: Engine) -> None:
    from regthreads.db.repo import extraction as repo
    from regthreads.db.repo import sources as sources_repo
    from regthreads.extract.llm import runner as llm_runner
    from regthreads.extract.rules import runner as rules_runner
    from tests.integration.test_rules_stage import CIRCULAR

    with Session(bind=synced_db) as s:
        source = sources_repo.get_by_key(s, "rbi_notifications")
        assert source is not None
        event = make_event(s, source, title="Know your customer norms", text=CIRCULAR)
        rules_runner.run(s)
        s.refresh(event)
        snap = event.extraction_meta["rules_values"]
        assert snap["applies_to"] == list(event.applies_to) and snap["applies_to_confidence"] == 0.9
        assert snap["effective_date"] == "2027-04-01" and snap["scores"] and snap["verticals"]
        # a model answer (as an earlier EXTRACTION_VERSION left it): different values, high confidence
        repo.write_llm(
            s, event.id,
            {"applies_to": ["NBFC"], "applies_to_confidence": 0.99, "effective_date": dt.date(2030, 1, 1),
             "effective_date_confidence": 0.99, "change_type_confidence": 0.99},
            {"verticals": {"source": "llm"}}, model="m", version=1,
        )  # fmt: skip
        s.refresh(event)
        assert event.applies_to == ["NBFC"]
        state = llm_runner.rules_state(event)
        assert state.applies_to == snap["applies_to"] and state.applies_to_confidence == 0.9
        assert state.effective_date == dt.date(2027, 4, 1) and state.effective_date_confidence == 0.9
        assert state.scores == snap["scores"]  # even though the model's write replaced meta["verticals"]


def test_an_event_without_a_snapshot_still_works_from_its_columns(clean_db: Engine) -> None:
    from regthreads.extract.llm import runner as llm_runner

    with Session(bind=clean_db) as s:
        event = circular(s, "Rows from before the snapshot existed", DAY1, ExtractionStatus.RULES_DONE,
                         applies_to=["SCB"], applies_to_confidence=0.9)  # fmt: skip
        assert llm_runner.rules_state(event).applies_to == ["SCB"]


# --------------------------------------------------------------------------- 14-16. the review page
def _current_links(html: str) -> list[str]:
    import re

    return re.findall(r'<a href="(/[a-z]*)"[^>]*aria-current="page"', html)


def _flagged_with_codes(s: Session) -> str:
    from regthreads.db.repo import sources as sources_repo

    source = sources_repo.get_by_key(s, "rbi_notifications")
    assert source is not None
    event = make_event(
        s, source, title="Flagged for audience", needs_review=True, review_reason="Audience unclear",
        status=ExtractionStatus.RULES_DONE, applies_to=["SCB", "NBFC"],
    )  # fmt: skip
    s.commit()
    return str(event.id)


def test_the_review_form_is_laid_out_in_normal_flow(client: TestClient, synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        _flagged_with_codes(s)
    page = client.get("/review").text
    start = page.index('<form class="sec glass review"')
    form = page[start : page.index("</form>", start)]
    assert 'class="pop-actions"' not in form  # that class is the popover's sticky, negative-margin footer
    assert 'class="form-actions"' in form
    css = (__import__("pathlib").Path(__file__).parents[2] / "src/regthreads/api/static/app.css").read_text()
    rule = next(line for line in css.splitlines() if line.startswith(".form-actions"))
    assert "sticky" not in rule and "margin-bottom: -" not in rule and "bottom: -" not in rule


def test_who_it_applies_to_is_a_checklist_by_label_not_a_box_of_codes(client: TestClient, synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        event_id = _flagged_with_codes(s)
    page = client.get("/review").text
    form = page[page.index(f'data-review="{event_id}"') :]
    assert "<details" in form and 'name="applies_to"' in form
    assert 'placeholder="Codes separated' not in page  # no free-text box of raw codes
    assert "Scheduled Commercial Banks" in form and "Non-Banking Financial Companies" in form  # the labels
    ticked = __import__("re").findall(r'name="applies_to" value="([A-Z_]+)" checked', form)
    assert sorted(ticked) == ["NBFC", "SCB"]
    assert 'value="RRB"' in form and 'value="RRB" checked' not in form  # the rest are offered, unticked
    assert 'data-applies-initial="NBFC,SCB"' in form or 'data-applies-initial="SCB,NBFC"' in form


def test_the_top_bar_highlights_the_page_you_are_on_and_links_the_review_queue(
    client: TestClient, synced_db: Engine
) -> None:
    assert _current_links(client.get("/review").text) == ["/review"]
    assert _current_links(client.get("/settings").text) == ["/settings"]
    assert _current_links(client.get("/digests").text) == ["/digests"]
    assert _current_links(client.get("/sources").text) == ["/sources"]
    assert 'href="/review"' in client.get("/").text  # reachable from the briefing's top bar
