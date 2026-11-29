"""Phase 5 against a real database: health and alerts, the §2.5 failure semantics, prune, freshness, the backtest
confirmations, the backfill tooling and the /sources page. Nothing touches the network or a model."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from regthreads import features, pipeline
from regthreads.api.app import create_app
from regthreads.cli import app
from regthreads.db.models import (
    Alert,
    AlertKind,
    Event,
    ExtractionStatus,
    FetchRun,
    GoldItem,
    LlmBatch,
    LlmCall,
    RawDocument,
    RunStatus,
    SourceType,
    Vertical,
)
from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo import pipeline_state
from regthreads.db.repo import sources as sources_repo
from regthreads.eval import freshness
from regthreads.extract.llm import batch, runner
from regthreads.fetch import backfill, driver
from regthreads.fetch.http import PoliteClient
from regthreads.health import runner as health
from regthreads.maintenance import prune
from regthreads.parse import runner as parse_runner
from regthreads.settings import reset_settings_cache
from tests.helpers import FIXTURES
from tests.integration.conftest import SessionFactory
from tests.integration.factories import make_event, make_raw, make_source
from tests.llm_helpers import FakeLlm, settings

pytestmark = pytest.mark.integration

NOW = dt.datetime(2026, 9, 29, 5, 0, tzinfo=dt.UTC)  # Tuesday 10:30 IST
KEY = "test-key-0123456789"
AUTH = {"X-API-Key": KEY}


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.fail = fail

    def send(self, subject: str, markdown_text: str, html: str) -> None:
        if self.fail:
            raise OSError("mail server down")
        self.sent.append(markdown_text)


def runs(s: Session, source_id: int, *specs: tuple[dt.timedelta, RunStatus, int]) -> None:
    for ago, status, new in specs:
        started = NOW - ago
        s.add(FetchRun(source_id=source_id, started_at=started, finished_at=started, status=status, items_new=new))
    s.flush()


def alerts(s: Session) -> list[Alert]:
    return list(s.execute(select(Alert).order_by(Alert.id)).scalars())


def editorial(s: Session, key: str = "editorial_x", gap: int = 24, cadence: int = 60):  # type: ignore[no-untyped-def]
    src = make_source(s, key, issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
    src.expected_max_gap_hours, src.cadence_minutes = gap, cadence
    s.flush()
    return src


# --------------------------------------------------------------------------- health: one alert per condition per day
def test_staleness_and_fetch_error_each_raise_one_alert_a_day_and_again_the_next(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(hours=30), RunStatus.OK, 2), (dt.timedelta(hours=1), RunStatus.ERROR, 0))
        first = health.run(s, now=NOW, settings=settings(), holidays=())
        assert first.counts == {"alerts": 2}
        kinds = {a.kind for a in alerts(s)}
        assert kinds == {AlertKind.STALENESS, AlertKind.FETCH_ERROR}
        assert all(a.source_id == src.id for a in alerts(s))
        assert health.run(s, now=NOW + dt.timedelta(hours=3), settings=settings(), holidays=()).counts == {"alerts": 0}
        tomorrow = health.run(s, now=NOW + dt.timedelta(days=1), settings=settings(), holidays=())
        assert tomorrow.counts == {"alerts": 2}  # still broken: a fresh fingerprint on the next IST date
        assert len({a.fingerprint for a in alerts(s)}) == 4


def test_a_healthy_source_and_a_disabled_one_raise_nothing(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        fine = editorial(s)
        runs(s, fine.id, (dt.timedelta(minutes=20), RunStatus.OK, 1))
        off = editorial(s, "editorial_off")
        off.enabled = False
        runs(s, off.id, (dt.timedelta(days=9), RunStatus.ERROR, 0))
        assert health.run(s, now=NOW, settings=settings(), holidays=()).counts == {"alerts": 0}


def test_an_open_breaker_is_re_alerted_once_every_ist_day_while_it_stays_open(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(minutes=10), RunStatus.OK, 1))
        sources_repo.save_breaker(s, src.id, 5, NOW + dt.timedelta(hours=5))
        s.commit()
        assert health.run(s, now=NOW, settings=settings(), holidays=()).counts == {"alerts": 1}
        assert health.run(s, now=NOW + dt.timedelta(hours=1), settings=settings(), holidays=()).counts == {"alerts": 0}
        s.expire_all()
        next_day = health.run(s, now=NOW + dt.timedelta(days=1), settings=settings(), holidays=())
        assert next_day.counts["alerts"] >= 1
        opened = [a for a in alerts(s) if a.kind == AlertKind.CIRCUIT_OPEN]
        assert len(opened) == 2 and opened[0].fingerprint != opened[1].fingerprint


def test_the_budget_warning_and_the_exhausted_alert_can_both_fire_on_the_same_day(clean_db: Engine) -> None:
    cfg = settings(llm_daily_budget_usd=10.0)
    now = dt.datetime.now(dt.UTC)

    def spend(s: Session, usd: float) -> None:
        llm_repo.record_call(
            s, event_id=None, purpose="extract", model="m", provider="p", structured_mode="prompt", cost_usd=usd,
            cost_source="override", latency_ms=1, status="ok",
        )  # fmt: skip

    with Session(bind=clean_db) as s:
        assert health.run(s, now=now, settings=cfg, holidays=()).counts == {"alerts": 0}
        spend(s, 8.5)
        assert health.run(s, now=now, settings=cfg, holidays=()).counts == {"alerts": 1}
        spend(s, 2.0)
        assert health.run(s, now=now, settings=cfg, holidays=()).counts == {"alerts": 1}
        assert health.run(s, now=now, settings=cfg, holidays=()).counts == {"alerts": 0}
        fps = sorted(a.fingerprint.rsplit(":", 1)[0] for a in alerts(s))
        assert fps == ["budget:exhausted", "budget:warning"]
        zero = settings(llm_daily_budget_usd=0.0)  # rules-only mode: no cap to warn about
        assert health.run(s, now=now, settings=zero, holidays=()).counts == {"alerts": 0}


def test_the_llm_stage_alert_and_the_health_warning_do_not_suppress_each_other(clean_db: Engine) -> None:
    from regthreads.db.repo import alerts as alerts_repo

    with Session(bind=clean_db) as s:
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "warn", key=alerts_repo.BUDGET_WARNING, now=NOW)
        assert alerts_repo.raise_once(s, AlertKind.BUDGET, "spent", key=alerts_repo.BUDGET_EXHAUSTED, now=NOW)
        assert not alerts_repo.raise_once(s, AlertKind.BUDGET, "again", key=alerts_repo.BUDGET_EXHAUSTED, now=NOW)


def test_health_is_one_switch_and_works_with_the_shipped_empty_holiday_list(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(hours=1), RunStatus.OK, 1))
        assert health.run(s, now=NOW, settings=settings()).counts == {"alerts": 0}  # holidays=None: reads the file
        features.set_enabled(s, "health_checks", False)
        assert health.run(s, now=NOW, settings=settings()).skipped


# --------------------------------------------------------------------------- alert delivery
def test_alerts_go_out_once_through_the_injected_senders(clean_db: Engine) -> None:
    mail, chat = Recorder(), Recorder()
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(hours=30), RunStatus.OK, 2))
        report = health.run(s, now=NOW, settings=settings(), holidays=(), email_sender=mail, telegram_sender=chat)
        assert report.note == "email: sent; telegram: sent"
        assert len(mail.sent) == len(chat.sent) == 1 and "staleness" in mail.sent[0]
        assert all(a.sent_at is not None for a in alerts(s))
        health.run(s, now=NOW, settings=settings(), holidays=(), email_sender=mail, telegram_sender=chat)
        assert len(mail.sent) == 1  # nothing new, nothing resent


def test_an_unconfigured_channel_is_not_a_failure_and_the_alert_waits(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(hours=30), RunStatus.OK, 2))
        report = health.run(s, now=NOW, settings=settings(), holidays=())  # no SMTP, no Telegram: real senders absent
        assert report.note == "email: not configured; telegram: not configured"
        assert [a.sent_at for a in alerts(s)] == [None, None]  # still unsent: they go out once a channel exists
        late = Recorder()
        health.run(s, now=NOW, settings=settings(), holidays=(), telegram_sender=late)
        assert len(late.sent) == 1 and all(a.sent_at is not None for a in alerts(s))


def test_each_alert_channel_has_its_own_switch_and_a_failing_server_retries_next_hour(clean_db: Engine) -> None:
    broken, chat = Recorder(fail=True), Recorder()
    with Session(bind=clean_db) as s:
        src = editorial(s)
        runs(s, src.id, (dt.timedelta(hours=30), RunStatus.OK, 2))
        features.set_enabled(s, "alerts_telegram", False)
        report = health.run(s, now=NOW, settings=settings(), holidays=(), email_sender=broken, telegram_sender=chat)
        assert report.note == "email: failed: OSError; telegram: switched off" and chat.sent == []
        assert all(a.sent_at is None for a in alerts(s))  # unsent, and no alert about the failed alert
        assert {a.kind for a in alerts(s)} == {AlertKind.STALENESS, AlertKind.FETCH_ERROR}
        features.set_enabled(s, "alerts_email", False)
        features.set_enabled(s, "alerts_telegram", True)
        health.run(s, now=NOW, settings=settings(), holidays=(), email_sender=broken, telegram_sender=chat)
        assert len(chat.sent) == 1 and all(a.sent_at is not None for a in alerts(s))


# --------------------------------------------------------------------------- §2.5 failure semantics
FEED = "https://www.sebi.gov.in/sebirss.xml"


def failing_client() -> tuple[PoliteClient, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen.append(str(request.url))
        return httpx.Response(500, text="down")

    client = PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    return client, seen


def test_five_consecutive_fetch_errors_open_the_breaker_and_raise_exactly_one_alert(
    clean_db: Engine, tmp_path: Path
) -> None:
    client, seen = failing_client()
    with Session(bind=clean_db) as s:
        source = make_source(s, "sebi_rss", issuer="SEBI", url=FEED)
        s.commit()
        for attempt in range(1, 5):
            assert driver.run(s, source, client, data_dir=tmp_path).status == "error"
            s.commit()
            assert alerts(s) == [], f"attempt {attempt}: the breaker is not open yet"
        assert driver.run(s, source, client, data_dir=tmp_path).status == "error"  # the fifth
        s.commit()
        (alert,) = alerts(s)
        assert alert.kind == AlertKind.CIRCUIT_OPEN and alert.source_id == source.id and "5 consecutive" in alert.message
        requests_before = len(seen)
        assert driver.run(s, source, client, data_dir=tmp_path).status == "degraded"  # paused: no request is made
        s.commit()
        assert len(seen) == requests_before and len(alerts(s)) == 1


def test_a_parse_is_tried_three_times_then_the_event_fails_with_one_alert(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        raw = make_raw(s, source, None, storage_path="raw/zz/gone.html")  # the stored bytes cannot be read
        event = make_event(s, source, raw=raw)
        for attempt in (1, 2):
            assert parse_runner.run(s, data_dir=tmp_path).report.counts["failed"] == 1
            s.refresh(event)
            assert (raw.parse_attempts, event.extraction_status) == (attempt, ExtractionStatus.PENDING)
            assert alerts(s) == []
        parse_runner.run(s, data_dir=tmp_path)  # the third and last
        s.refresh(event)
        assert (raw.parse_attempts, event.extraction_status) == (3, ExtractionStatus.FAILED)
        assert event.review_reason == "parse_failed"
        (alert,) = alerts(s)
        assert alert.kind == AlertKind.PARSE_FAILURE and "1 document" in alert.message
        assert parse_runner.run(s, data_dir=tmp_path).report.counts["failed"] == 0  # never a fourth attempt
        health.run(s, now=dt.datetime.now(dt.UTC), settings=settings(), holidays=())
        assert len(alerts(s)) == 1  # the health run's parse_failure shares the fingerprint


def test_the_other_two_failure_rules_are_covered_where_the_stage_lives() -> None:
    """Schema-invalid output after the repair retry leaves the event `rules_done` and flagged, and budget exhaustion is
    a clean exit with one alert, not an error: `test_llm_stage.py::test_still_invalid_after_the_retry_flags_the_event_
    and_it_stays_rules_done` and `::test_with_a_zero_cap_the_stage_exits_cleanly_and_writes_exactly_one_budget_alert`."""
    import tests.integration.test_llm_stage as stage

    assert callable(stage.test_still_invalid_after_the_retry_flags_the_event_and_it_stays_rules_done)
    assert callable(stage.test_with_a_zero_cap_the_stage_exits_cleanly_and_writes_exactly_one_budget_alert)


# --------------------------------------------------------------------------- prune
def test_prune_deletes_old_history_but_keeps_what_the_next_fetch_reads_and_gold_pinned_documents(
    clean_db: Engine,
) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s)
        old = dt.timedelta(days=200)
        for days, status, etag, listing in (
            (200, RunStatus.OK, "e1", "h1"), (150, RunStatus.OK, None, None), (120, RunStatus.ERROR, None, None),
            (100, RunStatus.OK, "e2", "h2"), (95, RunStatus.OK, None, None), (91, RunStatus.ERROR, None, None),
            (10, RunStatus.OK, None, None), (2, RunStatus.ERROR, None, None),
        ):  # fmt: skip
            started = NOW - dt.timedelta(days=days)
            s.add(FetchRun(source_id=src.id, started_at=started, status=status, etag=etag, listing_hash=listing))
        raw = make_raw(s, src, "pinned body")
        make_event(s, src, raw=raw, title="pinned")
        s.add(GoldItem(raw_document_hash=raw.content_hash, url="u", expected={}, labeled_by="t"))
        s.flush()
        assert old  # (kept for readability above)
        report = prune.run(s, now=NOW)
        # 91+ days old: 200 (e1), 150, 120, 100 (e2, the newest with validators), 95, 91 -> only the *newest*
        # validators/listing-hash row (100 days, e2/h2) survives; the other five go.
        assert report.counts == {"fetch_runs_deleted": 5}
        left = sorted((NOW - r.started_at).days for r in s.execute(select(FetchRun)).scalars())
        assert left == [2, 10, 100]
        assert s.execute(select(func.count()).select_from(RawDocument)).scalar_one() == 1  # the gold-pinned document
        assert prune.run(s, now=NOW).counts == {"fetch_runs_deleted": 0}  # idempotent
        features.set_enabled(s, "prune", False)
        assert prune.run(s, now=NOW).skipped


# --------------------------------------------------------------------------- freshness
def test_freshness_measures_rbi_and_npci_capture_delay(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi, npci = make_source(s), make_source(s, "npci_upi", issuer="NPCI")
        news = editorial(s)
        for source, minutes in ((rbi, 10), (rbi, 30), (npci, 60), (news, 5000)):
            make_event(
                s, source, published_at=NOW - dt.timedelta(minutes=minutes), created_at=NOW  # type: ignore[arg-type]
            )
        report = freshness.measure(s, 30, now=NOW + dt.timedelta(hours=1))
        assert report.delays == (600.0, 1800.0, 3600.0)  # the news item is not an RBI/NPCI document
        assert report.passed and "documents: 3" in report.render()
        assert freshness.measure(s, 30, now=NOW + dt.timedelta(days=60)).empty


def test_the_freshness_command_exits_non_zero_on_an_empty_window(clean_db: Engine) -> None:
    result = CliRunner().invoke(app, ["eval", "freshness", "--days", "7"])
    assert result.exit_code == 1 and "not a pass" in result.output


# --------------------------------------------------------------------------- confirmations (thread_reviews, D-156)
@pytest.fixture
def client(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_KEY", KEY)
    reset_settings_cache()
    with TestClient(create_app()) as c:
        yield c
    reset_settings_cache()


def test_a_person_confirms_a_thread_and_the_backtest_counts_it(client: TestClient, clean_db: Engine) -> None:
    from regthreads.link import threads as th

    with Session(bind=clean_db) as s:
        rbi, sebi = make_source(s), make_source(s, "sebi_rss", issuer="SEBI")
        a = make_event(s, rbi, title="RBI part", status=ExtractionStatus.RULES_DONE)
        b = make_event(s, sebi, title="SEBI part", status=ExtractionStatus.RULES_DONE)
        from regthreads.db.models import LinkOrigin, LinkType
        from regthreads.db.repo import citations as citations_repo

        citations_repo.upsert_link(s, b.id, a.id, LinkType.CITES, 0.95, LinkOrigin.RULE, {})
        th.run(s)
        s.commit()
        thread_id = str(a.thread_id)
        assert th.backtest(s, dt.date(2026, 1, 1)).confirmed == {}
    assert client.post(f"/api/v1/threads/{thread_id}/confirm").status_code == 401
    assert client.post("/api/v1/threads/nope/confirm", headers=AUTH).status_code in (400, 404)
    assert client.post(f"/api/v1/threads/{'0' * 8}-0000-0000-0000-{'0' * 12}/confirm", headers=AUTH).status_code == 404
    done = client.post(f"/api/v1/threads/{thread_id}/confirm", headers=AUTH)
    assert done.status_code == 200 and done.json()["newly_confirmed"] is True
    assert client.post(f"/api/v1/threads/{thread_id}/confirm", headers=AUTH).json()["newly_confirmed"] is False
    with Session(bind=clean_db) as s:
        report = th.backtest(s, dt.date(2026, 1, 1))
        assert list(report.confirmed) == [thread_id] and "1 confirmed by a person" in report.render(dt.date(2026, 1, 1))
        assert CliRunner().invoke(app, ["threads", "confirm", thread_id]).output.strip() == "already confirmed"
    assert CliRunner().invoke(app, ["threads", "confirm", "nope"]).exit_code != 0


# --------------------------------------------------------------------------- the /sources page and API
def test_the_sources_page_and_api_show_the_real_staleness_breaker_and_error_facts(
    client: TestClient, clean_db: Engine
) -> None:
    with Session(bind=clean_db) as s:
        src = editorial(s, gap=1)
        now = dt.datetime.now(dt.UTC)
        s.add(FetchRun(source_id=src.id, started_at=now - dt.timedelta(hours=30), status=RunStatus.OK, items_new=1))
        s.add(FetchRun(source_id=src.id, started_at=now - dt.timedelta(minutes=5), status=RunStatus.ERROR, error="x"))
        s.flush()
        sources_repo.save_breaker(s, src.id, 5, now + dt.timedelta(hours=4))
        s.commit()
    page = client.get("/sources").text
    assert "Paused after 5 failures in a row, until" in page and "Nothing new since" in page
    row = client.get("/api/v1/sources").json()["items"][0]["health"]
    assert row["is_stale"] is True and row["consecutive_errors"] == 5 and row["degraded_until"] and row["stale_since"]
    assert client.get("/api/v1/sources/editorial_x/health").json() == row


# --------------------------------------------------------------------------- backfill tooling
def test_the_backfill_is_off_until_its_switch_is_turned_on(clean_db: Engine, factory: SessionFactory, tmp_path: Path) -> None:
    with factory() as s:
        make_source(s, "rbi_circular_index")
    client = PoliteClient(
        contact_email="t@example.invalid", transport=httpx.MockTransport(lambda r: httpx.Response(500)), sleep=lambda s: None
    )
    with pytest.raises(backfill.BackfillRefused, match="'backfill' switch is off"):
        backfill.run("rbi_circular_index", client=client, data_dir=tmp_path, session_factory=factory)
    for command in (["backfill", "rbi_circular_index"], ["extract", "batch-submit"], ["extract", "batch-poll"]):
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 1 and "switch is off" in result.output + (result.stderr or "")


def test_an_rbi_archive_backfill_creates_the_documents_once(clean_db: Engine, factory: SessionFactory, tmp_path: Path) -> None:
    index = (FIXTURES / "rbi_circular_index" / "listing.html").read_bytes()
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path.endswith("BS_CircularIndexDisplay.aspx") and not request.url.query:
            if request.method == "POST":
                posts.append(request.content.decode())
                return httpx.Response(200, content=index.replace(b"?Id=", b"?Id=9"))
            return httpx.Response(200, content=index)
        return httpx.Response(200, html="<html><body><p>Circular body.</p></body></html>")

    client = PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with factory() as s:
        make_source(s, "sebi_rss", issuer="SEBI")
        make_source(
            s, "rbi_circular_index", url="https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx",
            config={"table_selector": "table.tablebg", "row_link_selector": "td:first-child a.link2"},
        )  # fmt: skip
        features.set_enabled(s, "backfill", True)
    with pytest.raises(backfill.BackfillRefused, match="no verified archive"):
        backfill.run("sebi_rss", client=client, data_dir=tmp_path, years=[2024], session_factory=factory)
    first = backfill.run("rbi_circular_index", client=client, data_dir=tmp_path, years=[2024], session_factory=factory)
    assert (first.status, first.items_seen, first.items_new) == ("ok", 42, 42) and len(posts) == 1
    assert "hdnYear=2024" in posts[0] and "__VIEWSTATE=" in posts[0]
    second = backfill.run("rbi_circular_index", client=client, data_dir=tmp_path, years=[2024], session_factory=factory)
    assert second.items_new == 0  # a repeat creates nothing
    with factory() as s:
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 42


def candidates(s: Session, n: int) -> list[Event]:
    from tests.integration.test_llm_stage import TEXT

    source = sources_repo.get_by_key(s, "rbi_notifications")
    assert source is not None
    return [
        make_event(
            s, source, title=f"Doc {i}", text=TEXT + str(i), status=ExtractionStatus.RULES_DONE,
            relevance_score=0.6, verticals=[Vertical.PAYMENTS], published_at=NOW - dt.timedelta(days=i),
        )
        for i in range(n)
    ]  # fmt: skip


def test_the_sequential_backend_goes_oldest_first_throttled_and_records_a_batch(synced_db: Engine) -> None:
    clock = [0.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    fake = FakeLlm()
    with Session(bind=synced_db) as s:
        evs = candidates(s, 3)  # Doc 2 is the oldest
        backend = batch.SequentialBackend(fake, sleep=sleep, monotonic=lambda: clock[0])
        sub = backend.submit(s, settings(llm_backfill_rpm=30, llm_daily_budget_usd=5.0), limit=10)
        assert sub.request_count == 3 and slept == [2.0, 2.0]  # 30 a minute: 2 s apart
        assert [e["user_block"].count("Doc 2") > 0 for e in fake.calls] == [True, False, False]  # oldest first
        (row,) = s.execute(select(LlmBatch)).scalars()
        assert (row.backend, row.status, row.request_count, row.results_ingested) == ("sequential", "ended", 3, True)
        assert row.completed_at is not None and backend.poll(s, row)
        assert all(s.get(Event, e.id).extraction_status == ExtractionStatus.LLM_DONE for e in evs)  # type: ignore[union-attr]
        again = backend.submit(s, settings(), limit=10)
        assert again.request_count == 0 and len(fake.calls) == 3  # nothing left to do


def test_the_sequential_backend_stays_under_the_budget_and_a_raised_cap_lets_it_continue(synced_db: Engine) -> None:
    fake = FakeLlm()
    with Session(bind=synced_db) as s:
        candidates(s, 3)
        backend = batch.SequentialBackend(fake, sleep=lambda s: None)
        (planned,) = runner.plan(s, settings(), 1)
        estimate = planned.estimate_usd
        assert estimate is not None and estimate > 0.001
        tight = settings(llm_daily_budget_usd=estimate + 0.0005)  # a call is estimated at E and costs $0.001
        sub = backend.submit(s, tight, limit=10)
        assert sub.request_count == 1 and sub.note == "budget exhausted"
        s.commit()
        assert s.execute(select(func.count()).select_from(LlmCall)).scalar_one() == 1
        wide = settings(llm_daily_budget_usd=50.0)  # `--daily-budget 50` for the run
        assert backend.submit(s, wide, limit=10).request_count == 2


def test_the_provider_backends_fail_helpfully_from_the_command_line(
    clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "backfill", True)
        s.commit()
    monkeypatch.setenv("LLM_BATCH_BACKEND", "vertex")
    reset_settings_cache()
    try:
        result = CliRunner().invoke(app, ["extract", "batch-submit", "--limit", "5", "--daily-budget", "2"])
        assert result.exit_code == 1
        assert "not verified" in result.output + (result.stderr or "")
    finally:
        reset_settings_cache()


# --------------------------------------------------------------------------- the tick and the CLI
def test_the_tick_can_run_the_health_stage_and_the_health_command_runs(
    clean_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    report = pipeline.tick(data_dir=tmp_path, session_factory=factory, with_health=True)
    assert report.ok, report.errors
    assert report.stages[-1].stage == "health"
    result = CliRunner().invoke(app, ["health"])
    assert result.exit_code == 0 and "health: alerts=0" in result.output
    assert "prune: fetch_runs_deleted=0" in CliRunner().invoke(app, ["prune"]).output
    with factory() as s:
        assert pipeline_state.get(s, pipeline_state.TICK_KEY) is not None
