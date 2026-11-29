"""Phase 4 against a real database: the news and community layers, retention of bodies, the digest, review, the
settings switches, the feed and the pages. Nothing here touches the network or a model."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import features, pipeline
from regthreads.api.app import create_app
from regthreads.db.models import (
    Digest,
    Event,
    EventCompany,
    ExtractionStatus,
    GoldItem,
    RawDocument,
    RetentionPolicy,
    Review,
    SourceType,
    Vertical,
)
from regthreads.db.repo import pipeline_state
from regthreads.digest import send, service
from regthreads.fetch import driver
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.service import fetch_source
from regthreads.link import companies
from regthreads.settings import Settings, reset_settings_cache
from tests.helpers import FIXTURES
from tests.integration.conftest import SessionFactory
from tests.integration.factories import make_event, make_source

pytestmark = pytest.mark.integration

KEY = "test-key-0123456789"
AUTH = {"X-API-Key": KEY}
BODY_MARKER = "ZZ-ARTICLE-BODY-MUST-NOT-BE-STORED-ZZ"
NOW = dt.datetime(2026, 9, 24, 3, 0, tzinfo=dt.UTC)  # 08:30 IST


def article_client(feed: bytes, seen: list[str]) -> PoliteClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen.append(str(request.url))
        if str(request.url) == "https://feed.example.invalid/rss":
            return httpx.Response(200, content=feed, headers={"content-type": "application/rss+xml"})
        html = f"<html><body><article><p>{BODY_MARKER} UPI payment aggregator news.</p></article></body></html>"
        return httpx.Response(200, html=html, headers={"content-type": "text/html"})

    return PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None)


def editorial(s: Session, key: str = "editorial_entrackr") -> Any:
    return make_source(
        s, key, issuer="Entrackr", source_type=SourceType.EDITORIAL, is_fact_source=False,
        retention=RetentionPolicy.EXCERPT, url="https://feed.example.invalid/rss",
    )  # fmt: skip


def all_text(s: Session) -> str:
    """Every column of every raw document and event, as one string."""
    rows: list[str] = []
    for model in (RawDocument, Event):
        for obj in s.execute(select(model)).scalars():
            rows.append(repr({c.name: getattr(obj, c.name) for c in model.__table__.columns}))
    return "\n".join(rows)


# --------------------------------------------------------------------------- bodies are never stored
def test_an_editorial_article_body_reaches_neither_the_database_nor_the_disk(clean_db: Engine, tmp_path: Path) -> None:
    feed = (FIXTURES / "editorial_entrackr" / "listing.xml").read_bytes()
    seen: list[str] = []
    with Session(bind=clean_db) as s:
        source = editorial(s)
        report = driver.run(s, source, article_client(feed, seen), data_dir=tmp_path)
        s.commit()
        assert report.status == "ok" and report.items_new > 0, report
        assert any(url != "https://feed.example.invalid/rss" for url in seen)  # the article WAS fetched ...
        assert BODY_MARKER not in all_text(s)  # ... and nothing of it persisted
        for raw in s.execute(select(RawDocument)).scalars():
            assert raw.storage_path is None and raw.text_method.value == "feed"
            assert raw.text is None or len(raw.text) <= 300
        assert list(tmp_path.rglob("*")) == []  # not even a spool file
        for event in s.execute(select(Event)).scalars():
            assert event.is_fact_source is False and (event.excerpt is None or len(event.excerpt) <= 300)


def test_the_keyword_gate_drops_what_is_not_about_payments_or_lending(clean_db: Engine, tmp_path: Path) -> None:
    feed = (
        b"<rss><channel><title>t</title>"
        b"<item><title>Cricket final tonight</title><link>https://feed.example.invalid/a</link></item>"
        b"<item><title>RBI tightens payment aggregator norms</title><link>https://feed.example.invalid/b</link>"
        b"<pubDate>Wed, 23 Sep 2026 10:00:00 +0530</pubDate></item></channel></rss>"
    )
    with Session(bind=clean_db) as s:
        report = driver.run(s, editorial(s, "editorial_x"), article_client(feed, []), data_dir=tmp_path)
        s.commit()
        assert (report.items_new, report.gated) == (1, 1)
        assert s.execute(select(Event.title)).scalar_one().startswith("RBI tightens")


def test_reddit_never_stores_the_author_and_a_second_fetch_adds_nothing(clean_db: Engine, tmp_path: Path) -> None:
    feed = (FIXTURES / "reddit_indiainvestments" / "synthetic" / "feed.atom").read_bytes()
    with Session(bind=clean_db) as s:
        source = make_source(
            s, "reddit_indiainvestments", issuer="Reddit", source_type=SourceType.COMMUNITY, is_fact_source=False,
            retention=RetentionPolicy.EXCERPT, url="https://feed.example.invalid/rss",
        )  # fmt: skip
        client = article_client(feed, [])
        first = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert (first.items_new, first.gated) == (1, 1)  # the index-fund post is not about fintech
        assert "synthetic_user" not in all_text(s) and BODY_MARKER not in all_text(s)
        second = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert second.items_new == 0
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 1


# --------------------------------------------------------------------------- one test per new switch
def test_the_news_and_community_switches_stop_their_fetches(clean_db: Engine, factory: SessionFactory, tmp_path: Path) -> None:
    feed = (FIXTURES / "editorial_entrackr" / "listing.xml").read_bytes()
    with factory() as s:
        editorial(s)
        make_source(
            s, "reddit_fintech", issuer="Reddit", source_type=SourceType.COMMUNITY, is_fact_source=False,
            retention=RetentionPolicy.EXCERPT, url="https://feed.example.invalid/rss",
        )  # fmt: skip
        features.set_enabled(s, "news_layer", False)
        features.set_enabled(s, "community_layer", False)
    seen: list[str] = []
    client = article_client(feed, seen)
    for key in ("editorial_entrackr", "reddit_fintech"):
        assert fetch_source(key, client=client, data_dir=tmp_path, session_factory=factory).status == "switched_off"
    assert seen == []  # not one request
    with factory() as s:
        features.set_enabled(s, "news_layer", True)
    assert fetch_source("editorial_entrackr", client=client, data_dir=tmp_path, session_factory=factory).status == "ok"
    with factory() as s:
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() > 0


def test_the_company_layer_switch_skips_the_stage(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "company_layer", False)
        assert companies.run(s).skipped
        features.set_enabled(s, "company_layer", True)
        assert not companies.run(s).skipped


def test_company_links_are_created_once(synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        from regthreads.db.repo import companies as companies_repo

        company = companies_repo.enabled(s)[0]
        source = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
        make_event(s, source, title=f"{company.name} launches a new product", status=ExtractionStatus.RULES_DONE)
        assert companies.run(s).counts["links"] >= 1
        links = s.execute(select(func.count()).select_from(EventCompany)).scalar_one()
        assert companies.run(s).counts["links"] == 0  # idempotent
        assert s.execute(select(func.count()).select_from(EventCompany)).scalar_one() == links


class Recorder:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, subject: str, markdown_text: str, html: str) -> None:
        self.sent.append(subject)


def hostile_item(s: Session) -> None:
    source = editorial(s, "editorial_x")
    make_event(
        s, source, title="<script>alert(1)</script> UPI [click](javascript:alert(2))",
        relevance_score=0.9, verticals=[Vertical.PAYMENTS], doc_kind=None, created_at=NOW - dt.timedelta(hours=1),
        status=ExtractionStatus.RULES_DONE,
    )  # fmt: skip


def test_the_digest_switch_stops_the_build(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "digest", False)
        assert service.run(s, now=NOW).stage.skipped
        assert s.execute(select(func.count()).select_from(Digest)).scalar_one() == 0


def test_a_digest_is_built_once_per_ist_date_sent_once_and_escaped(clean_db: Engine) -> None:
    mail, chat = Recorder(), Recorder()
    with Session(bind=clean_db) as s:
        hostile_item(s)
        first = service.run(s, now=NOW, email_sender=mail, telegram_sender=chat)
        assert first.created and first.sent.channels == {"email": "sent", "telegram": "sent"}
        second = service.run(s, now=NOW, email_sender=mail, telegram_sender=chat)
        assert not second.created and second.sent.channels == {"email": "already sent", "telegram": "already sent"}
        assert len(mail.sent) == len(chat.sent) == 1
        digest = s.execute(select(Digest)).scalar_one()
        assert digest.digest_date == dt.date(2026, 9, 24) and digest.event_count == 1
        assert "<script>" not in digest.content_md and "<script>" not in digest.content_html
        assert "href=\"javascript" not in digest.content_html


def test_the_email_and_telegram_switches_each_stop_their_own_channel(clean_db: Engine) -> None:
    mail, chat = Recorder(), Recorder()
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "digest_email", False)
        report = service.run(s, now=NOW, email_sender=mail, telegram_sender=chat).sent
        assert report.channels == {"email": "switched off", "telegram": "sent"}
        assert mail.sent == [] and len(chat.sent) == 1
        features.set_enabled(s, "digest_email", True)
        features.set_enabled(s, "digest_telegram", False)
        again = service.run(s, now=NOW, email_sender=mail, telegram_sender=chat).sent
        assert again.channels == {"email": "sent", "telegram": "switched off"}  # the late channel catches up
        assert len(mail.sent) == 1 and len(chat.sent) == 1


def test_an_unconfigured_channel_is_not_a_failure_and_a_failing_one_does_not_lose_the_digest(clean_db: Engine) -> None:
    class Broken:
        def send(self, subject: str, markdown_text: str, html: str) -> None:
            raise OSError("smtp down")

    with Session(bind=clean_db) as s:
        first = service.run(s, now=NOW, settings=Settings(_env_file=None))  # type: ignore[call-arg]
        assert first.sent.channels == {"email": "not configured", "telegram": "not configured"}
        assert first.digest is not None
    with Session(bind=clean_db) as s:
        s.execute(Digest.__table__.delete())
        again = service.run(s, now=NOW, email_sender=Broken())
        assert again.sent.channels["email"].startswith("failed") and again.digest is not None
        assert s.execute(select(func.count()).select_from(Digest)).scalar_one() == 1
    assert send  # the module under test is the one imported above


def test_a_second_tick_with_the_digest_creates_nothing_new(clean_db: Engine, factory: SessionFactory, tmp_path: Path) -> None:
    with factory() as s:
        hostile_item(s)

    def counts() -> tuple[int, int, int]:
        with factory() as s:
            return tuple(  # type: ignore[return-value]
                s.execute(select(func.count()).select_from(t)).scalar_one() for t in (Digest, Event, EventCompany)
            )

    first = pipeline.tick(data_dir=tmp_path, session_factory=factory, with_digest=True)
    assert first.ok, first.errors
    assert "digest" in first.ran
    before = counts()
    second = pipeline.tick(data_dir=tmp_path, session_factory=factory, with_digest=True)
    assert second.ok and counts() == before


# --------------------------------------------------------------------------- API
@pytest.fixture
def client(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_KEY", KEY)
    reset_settings_cache()
    with TestClient(create_app()) as c:
        yield c
    reset_settings_cache()


@pytest.fixture
def unkeyed(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("API_KEY", "")
    reset_settings_cache()
    with TestClient(create_app()) as c:
        yield c
    reset_settings_cache()


def flagged(clean_db: Engine) -> str:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        event = make_event(
            s, source, title="Flagged circular", needs_review=True, review_reason="The date was unclear",
            status=ExtractionStatus.RULES_DONE,
        )  # fmt: skip
        s.commit()
        return str(event.id)


def test_the_feature_switch_endpoint_needs_the_key_and_changes_a_real_stage(
    client: TestClient, clean_db: Engine
) -> None:
    listing = client.get("/api/v1/features").json()["items"]
    assert [f["key"] for f in listing] == [f.key for f in features.REGISTRY]
    body = {"enabled": False}
    assert client.put("/api/v1/features/company_layer", json=body).status_code == 401
    assert client.put("/api/v1/features/company_layer", json=body, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.put("/api/v1/features/nope", json=body, headers=AUTH).status_code == 404
    assert client.put("/api/v1/features/company_layer", json=body, headers=AUTH).json()["enabled"] is False
    with Session(bind=clean_db) as s:  # the Settings toggle really does make the pipeline stage skip
        assert companies.run(s).skipped


def test_with_no_key_configured_every_write_is_refused(unkeyed: TestClient, clean_db: Engine) -> None:
    event_id = flagged(clean_db)
    assert unkeyed.put("/api/v1/features/atom_feed", json={"enabled": False}, headers=AUTH).status_code == 401
    assert unkeyed.post(f"/api/v1/events/{event_id}/review", json={"fields": {}, "reviewer": "a"}, headers=AUTH).status_code == 401
    assert unkeyed.post("/api/v1/sources/rbi_drafts/run", headers=AUTH).status_code == 401


def test_a_review_marks_the_event_reviewed_records_each_field_and_can_become_a_gold_item(
    client: TestClient, clean_db: Engine
) -> None:
    event_id = flagged(clean_db)
    url = f"/api/v1/events/{event_id}/review"
    fields = {"effective_date": "2027-01-01", "change_type": "extension"}
    assert client.post(url, json={"fields": fields, "reviewer": "asha"}).status_code == 401
    assert client.post(url, json={"fields": fields, "reviewer": " "}, headers=AUTH).status_code == 400
    assert client.post(url, json={"fields": {"bogus": 1}, "reviewer": "asha"}, headers=AUTH).status_code == 400
    assert client.post(url, json={"fields": {"effective_date": "soon"}, "reviewer": "asha"}, headers=AUTH).status_code == 400
    done = client.post(url, json={"fields": fields, "reviewer": "asha", "promote_to_gold": True}, headers=AUTH)
    assert done.status_code == 200, done.text
    with Session(bind=clean_db) as s:
        event = s.execute(select(Event)).scalar_one()
        assert event.extraction_status == ExtractionStatus.REVIEWED
        assert event.effective_date == dt.date(2027, 1, 1) and event.needs_review is False
        assert event.extraction_meta["effective_date"]["source"] == "manual"
        assert event.extraction_meta["effective_date"]["reviewer"] == "asha"
        rows = {r.field: r.reviewer for r in s.execute(select(Review)).scalars()}
        assert rows == {"effective_date": "asha", "change_type": "asha"}
        gold = s.execute(select(GoldItem)).scalar_one()
        assert gold.labeled_by == "asha" and gold.event_id == event.id


def test_a_source_run_request_is_recorded_not_performed(client: TestClient, clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        make_source(s, "rbi_drafts")
        s.commit()
    assert client.post("/api/v1/sources/rbi_drafts/run").status_code == 401
    first = client.post("/api/v1/sources/rbi_drafts/run", headers=AUTH)
    again = client.post("/api/v1/sources/rbi_drafts/run", headers=AUTH)
    assert first.status_code == again.status_code == 202 and first.json() == again.json()  # one queued request
    assert client.post("/api/v1/sources/nope/run", headers=AUTH).status_code == 404
    with Session(bind=clean_db) as s:
        taken = pipeline_state.take_source_runs(s)
        assert [r["key"] for r in taken] == ["rbi_drafts"] and pipeline_state.take_source_runs(s) == []


def test_digests_sources_and_stats_endpoints(client: TestClient, clean_db: Engine) -> None:
    assert client.get("/api/v1/digests/latest").status_code == 404
    assert client.get("/api/v1/digests/not-a-date").status_code == 404
    with Session(bind=clean_db) as s:
        make_source(s, "rbi_drafts")
        hostile_item(s)
        service.run(s, now=NOW)
        s.commit()
    assert [d["digest_date"] for d in client.get("/api/v1/digests").json()["items"]] == ["2026-09-24"]
    latest = client.get("/api/v1/digests/latest").json()
    assert latest == client.get("/api/v1/digests/2026-09-24").json() and latest["event_count"] == 1
    assert sorted(s["key"] for s in client.get("/api/v1/sources").json()["items"]) == ["editorial_x", "rbi_drafts"]
    health = client.get("/api/v1/sources/rbi_drafts/health").json()
    assert health["last_run_at"] is None and health["is_stale"] is False
    assert client.get("/api/v1/sources/nope/health").status_code == 404
    stats = client.get("/api/v1/stats").json()
    assert stats["events_total"] == 1 and stats["threads_open"] == 0


def test_the_atom_feed_lists_eligible_events_and_has_a_switch(client: TestClient, clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        hostile_item(s)
        s.commit()
    resp = client.get("/feed.xml")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/atom+xml")
    assert resp.text.count("<entry>") == 1 and "urn:uuid:" in resp.text and "<script>" not in resp.text
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "atom_feed", False)
        s.commit()
    assert client.get("/feed.xml").status_code == 404


# --------------------------------------------------------------------------- pages
def test_the_settings_page_shows_every_switch_in_its_group_and_the_sources_read_only(
    client: TestClient, clean_db: Engine
) -> None:
    with Session(bind=clean_db) as s:
        make_source(s, "rbi_drafts", enabled=False)
        s.commit()
    page = client.get("/settings").text
    for feature in features.REGISTRY:
        assert f'data-feature="{feature.key}"' in page and feature.label in page
    for title in ("Collecting", "Reading documents", "Understanding them", "Connecting them", "Telling you about it"):
        assert title in page
    assert "config/sources.yaml" in page and "Switched off" in page and "disabled" not in page.split("Sources")[0][-200:]
    assert 'id="api-key"' in page and "admin.js" in page


def test_the_settings_page_is_read_only_and_says_how_to_fix_it_when_no_key_is_configured(unkeyed: TestClient) -> None:
    page = unkeyed.get("/settings").text
    assert "No access key is set up" in page and "API_KEY" in page
    assert 'id="api-key"' not in page and page.count("disabled") >= len(features.REGISTRY)


def test_the_review_page_lists_flagged_items(client: TestClient, clean_db: Engine) -> None:
    assert "Nothing is waiting" in client.get("/review").text
    event_id = flagged(clean_db)
    page = client.get("/review").text
    assert "Flagged circular" in page and "The date was unclear" in page and f'data-review="{event_id}"' in page
    assert "No access key is set up" not in page and 'id="api-key"' in page


def test_the_review_page_says_so_when_no_key_is_configured(unkeyed: TestClient, clean_db: Engine) -> None:
    flagged(clean_db)
    page = unkeyed.get("/review").text
    assert "No access key is set up" in page and "API_KEY" in page and "disabled" in page


def test_the_digest_pages(client: TestClient, clean_db: Engine) -> None:
    assert "No digest has been written yet" in client.get("/digests").text
    assert client.get("/digests/2026-09-24").status_code == 404 and client.get("/digests/xx").status_code == 404
    with Session(bind=clean_db) as s:
        hostile_item(s)
        service.run(s, now=NOW)
        s.commit()
    assert "/digests/2026-09-24" in client.get("/digests").text
    page = client.get("/digests/2026-09-24")
    assert page.status_code == 200 and "<script>alert" not in page.text and "href=\"javascript" not in page.text


def test_the_guided_tour_switch_decides_whether_the_tour_loads(client: TestClient, clean_db: Engine) -> None:
    assert "tour.js" in client.get("/").text and "tour-open" in client.get("/").text
    with Session(bind=clean_db) as s:
        features.set_enabled(s, "guided_tour", False)
        s.commit()
    off = client.get("/").text
    assert "tour.js" not in off and "tour-open" not in off and "tour-replay" not in off


def test_the_top_bar_links_the_new_pages(client: TestClient) -> None:
    page = client.get("/sources").text
    assert 'href="/digests"' in page and 'href="/settings"' in page


# --------------------------------------------------------------------------- §5.8 light extraction
LIGHT = {
    "summary": "A payments regulator tightened rules for aggregators.", "references_out": [],
    "mentions_issuers": ["RBI"], "mentions_companies": [], "topics": ["payments"], "relevance_score": 0.8,
    "sentiment": "neutral", "is_rumour": False,
}  # fmt: skip


def one_item_feed() -> bytes:
    return (
        b"<rss><channel><title>t</title><item><title>RBI tightens payment aggregator norms</title>"
        b"<link>https://feed.example.invalid/b</link><pubDate>Wed, 23 Sep 2026 10:00:00 +0530</pubDate></item>"
        b"</channel></rss>"
    )


def test_the_light_pass_is_budgeted_logged_and_never_persists_the_body(
    clean_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    from regthreads.db.repo import llm as llm_repo
    from regthreads.extract.llm import runner
    from regthreads.extract.rules import runner as rules_runner
    from tests.llm_helpers import FakeLlm, settings

    fake = FakeLlm(LIGHT)
    with factory() as s:
        editorial(s, "editorial_x")
    client = article_client(one_item_feed(), [])
    report = fetch_source(
        "editorial_x", client=client, data_dir=tmp_path, session_factory=factory, settings=settings(), light_caller=fake
    )
    assert report.items_new == 1 and len(fake.calls) == 1
    assert BODY_MARKER in fake.calls[0]["user_block"]  # the model saw the article, in memory
    with factory() as s:
        assert llm_repo.count_calls(s, "extract_light") == 1
        assert BODY_MARKER not in all_text(s)
        event = s.execute(select(Event)).scalar_one()
        assert event.extraction_meta["light"]["summary"] == LIGHT["summary"]
        rules_runner.run(s)  # the pipeline order: rules first, then the llm stage applies the stashed answer (no new call)
        runner.run(s, settings=settings(), caller=fake)
        assert len(fake.calls) == 1 and llm_repo.count_calls(s) == 1
        s.refresh(event)
        assert event.summary == LIGHT["summary"] and event.extraction_status == ExtractionStatus.LLM_DONE


def test_an_exhausted_budget_means_no_call_and_the_item_is_still_kept(
    clean_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    from tests.llm_helpers import FakeLlm, settings

    fake = FakeLlm(LIGHT)
    with factory() as s:
        editorial(s, "editorial_x")
    report = fetch_source(
        "editorial_x", client=article_client(one_item_feed(), []), data_dir=tmp_path, session_factory=factory,
        settings=settings(llm_daily_budget_usd=0.0), light_caller=fake,
    )  # fmt: skip
    assert report.items_new == 1 and fake.calls == []
    with factory() as s:
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 1


# --------------------------------------------------------------------------- CLI and scheduler
def test_digest_dry_run_prints_markdown_and_stores_nothing(clean_db: Engine) -> None:
    from typer.testing import CliRunner

    from regthreads.cli import app

    with Session(bind=clean_db) as s:
        hostile_item(s)
        s.commit()
    result = CliRunner().invoke(app, ["digest", "--dry-run", "--date", "2026-09-24"])
    assert result.exit_code == 0 and "# RegThreads — 2026-09-24" in result.output
    assert "<script>" not in result.output
    with Session(bind=clean_db) as s:
        assert s.execute(select(func.count()).select_from(Digest)).scalar_one() == 0
    assert CliRunner().invoke(app, ["digest", "--date", "yesterday"]).exit_code != 0
    built = CliRunner().invoke(app, ["digest"])
    assert built.exit_code == 0 and "built" in built.output
    again = CliRunner().invoke(app, ["digest"])
    assert "already built" in again.output
    with Session(bind=clean_db) as s:
        assert s.execute(select(func.count()).select_from(Digest)).scalar_one() == 1


def test_the_scheduler_performs_queued_source_runs_once(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    from regthreads import scheduler

    ran: list[str] = []
    monkeypatch.setattr(scheduler, "fetch_job", ran.append)
    with Session(bind=clean_db) as s:
        pipeline_state.queue_source_run(s, "rbi_drafts")
        s.commit()
    scheduler.run_requests_job()
    scheduler.run_requests_job()
    assert ran == ["rbi_drafts"]
