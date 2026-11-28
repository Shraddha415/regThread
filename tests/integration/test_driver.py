"""The fetch driver (§4.1): conditional GET, dedup, the breaker's persistence, failures, retention hand-off."""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads.db.models import Event, FetchRun, RawDocument, RunStatus, Source
from regthreads.db.repo import sources as sources_repo
from regthreads.fetch import base, driver
from regthreads.fetch.base import ListingItem, SourceAdapter
from regthreads.fetch.http import BREAKER_THRESHOLD, PoliteClient
from tests.integration.factories import make_event, make_source

pytestmark = pytest.mark.integration

FEED_URL = "https://www.sebi.gov.in/sebirss.xml"
LANDING = "https://www.sebi.gov.in/legal/circulars/sep-2026/a-circular_100001.html"


def feed(*links: str) -> bytes:
    items = "".join(
        f"<item><title>Circular {i}</title><link>{link}</link><pubDate>23 Sep, 2026 +0530</pubDate></item>"
        for i, link in enumerate(links, 1)
    )
    return f"<rss><channel><title>t</title><link>{FEED_URL}</link>{items}</channel></rss>".encode()


def client_for(handler: httpx.MockTransport | object) -> PoliteClient:
    return PoliteClient(
        contact_email="test@example.invalid", transport=handler, sleep=lambda s: None  # type: ignore[arg-type]
    )


def sebi_source(s: Session, **config: object) -> Source:
    cfg = {"doc_kind_by_path": {"/legal/circulars/": "circular"}, **config}
    return make_source(s, "sebi_rss", issuer="SEBI", url=FEED_URL, config=cfg)


def page(text: str) -> httpx.Response:
    return httpx.Response(200, html=f"<html><body><p>{text}</p></body></html>", headers={"content-type": "text/html"})


def test_a_new_item_becomes_a_raw_document_a_spooled_file_and_a_pending_stub(clean_db: Engine, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=feed(LANDING), headers={"etag": '"v1"'}) if str(request.url) == FEED_URL else page("Body.")

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        report = driver.run(s, source, client_for(httpx.MockTransport(handler)), data_dir=tmp_path)
        s.commit()
        assert (report.status, report.items_seen, report.items_new) == ("ok", 1, 1)

        raw = s.execute(select(RawDocument)).scalar_one()
        assert raw.url == LANDING and raw.mime == "text/html" and raw.text is None
        assert raw.content_hash == hashlib.sha256((tmp_path / raw.storage_path).read_bytes()).hexdigest()  # type: ignore[arg-type]
        event = s.execute(select(Event)).scalar_one()
        assert event.extraction_status.value == "pending"
        assert event.dedup_key == f"sebi_rss:{LANDING}"
        assert event.raw_document_id == raw.id and event.content_hash == raw.content_hash
        assert event.doc_kind is not None and event.doc_kind.value == "circular"
        assert event.published_at == dt.datetime(2026, 9, 22, 18, 30, tzinfo=dt.UTC)  # 00:00 IST, stored UTC
        run = s.execute(select(FetchRun)).scalar_one()
        assert (run.status, run.items_seen, run.items_new, run.etag, run.http_status) == (RunStatus.OK, 1, 1, '"v1"', 200)
        assert run.finished_at is not None and run.listing_hash


def test_etag_goes_on_the_listing_request_only_and_a_304_is_a_skipped_run(clean_db: Engine, tmp_path: Path) -> None:
    """D-041: sending a feed's ETag on a document request would produce a spurious 304 and lose documents."""
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen.append((str(request.url), request.headers.get("if-none-match")))
        if str(request.url) == FEED_URL:
            if request.headers.get("if-none-match") == '"v1"':
                return httpx.Response(304)
            return httpx.Response(200, content=feed(LANDING), headers={"etag": '"v1"'})
        return page("Body.")

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        client = client_for(httpx.MockTransport(handler))
        assert driver.run(s, source, client, data_dir=tmp_path).status == "ok"
        s.commit()
        second = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert second.status == "skipped" and second.items_new == 0
        assert seen == [(FEED_URL, None), (LANDING, None), (FEED_URL, '"v1"')]
        runs = list(s.execute(select(FetchRun).order_by(FetchRun.id)).scalars())
        assert [r.status for r in runs] == [RunStatus.OK, RunStatus.SKIPPED]
        assert runs[1].etag == '"v1"'  # carried forward, so the third run is conditional too
        assert runs[1].http_status == 304


def test_known_items_are_not_downloaded_again(clean_db: Engine, tmp_path: Path) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests.append(str(request.url))
        return httpx.Response(200, content=feed(LANDING)) if str(request.url) == FEED_URL else page("Body.")

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        client = client_for(httpx.MockTransport(handler))
        driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        again = driver.run(s, source, client, data_dir=tmp_path)
        assert (again.items_seen, again.items_known, again.items_new) == (1, 1, 0)
        assert requests.count(LANDING) == 1


def test_identical_bytes_reached_through_two_pages_share_one_raw_document(clean_db: Engine, tmp_path: Path) -> None:
    """§5.0: `raw_documents.content_hash` is UNIQUE; the second page still gets its event stub (rules merge them)."""
    second = LANDING.replace("100001", "100002")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=feed(LANDING, second)) if str(request.url) == FEED_URL else page("Same text.")

    with Session(bind=clean_db) as s:
        report = driver.run(s, sebi_source(s), client_for(httpx.MockTransport(handler)), data_dir=tmp_path)
        assert report.items_new == 2
        assert s.execute(select(func.count()).select_from(RawDocument)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 2
        assert len(set(s.execute(select(Event.raw_document_id)).scalars())) == 1


def test_a_failing_document_is_a_partial_run_and_does_not_stop_the_others(clean_db: Engine, tmp_path: Path) -> None:
    bad = LANDING.replace("100001", "100002")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        url = str(request.url)
        if url == FEED_URL:
            return httpx.Response(200, content=feed(bad, LANDING))
        return httpx.Response(404) if url == bad else page("Fine.")

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        report = driver.run(s, source, client_for(httpx.MockTransport(handler)), data_dir=tmp_path)
        s.commit()
        assert report.status == "partial" and report.items_new == 1 and len(report.errors) == 1 and report.restricted == []
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 1
        run = s.execute(select(FetchRun)).scalar_one()
        assert run.status == RunStatus.PARTIAL and "404" in (run.error or "")
        # D-042: a document failure is not a source failure and must not move the breaker
        assert sources_repo.load_breaker(s.get(Source, source.id))[0] == 0  # type: ignore[arg-type]


def test_a_listing_failure_is_an_error_run_that_counts_towards_the_breaker(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        client = client_for(httpx.MockTransport(lambda r: httpx.Response(200, text="User-agent: *\nAllow: /\n") if r.url.path == "/robots.txt" else httpx.Response(403)))
        report = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert report.status == "error"
        run = s.execute(select(FetchRun)).scalar_one()
        assert run.status == RunStatus.ERROR and "403" in (run.error or "")
        assert sources_repo.load_breaker(s.get(Source, source.id))[0] == 1  # type: ignore[arg-type]


def test_five_listing_failures_open_the_breaker_and_it_survives_a_restart_and_a_sync(
    clean_db: Engine, tmp_path: Path
) -> None:
    """D-042: the state lives in `sources.config`, so a *new process* (a fresh client) still honours it."""
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests.append(str(request.url))
        return httpx.Response(403)

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        for _ in range(BREAKER_THRESHOLD):
            driver.run(s, source, client_for(httpx.MockTransport(handler)), data_dir=tmp_path)  # a new client each time
            s.commit()
        s.refresh(source)
        failures, until = sources_repo.load_breaker(source)
        assert failures == BREAKER_THRESHOLD and until is not None
        assert until > dt.datetime.now(dt.UTC) + dt.timedelta(hours=5)

        runs_before = s.execute(select(func.count()).select_from(FetchRun)).scalar_one()
        count_before = len(requests)
        skipped = driver.run(s, source, client_for(httpx.MockTransport(handler)), data_dir=tmp_path)
        assert skipped.status == "degraded" and len(requests) == count_before  # nothing was requested
        assert s.execute(select(func.count()).select_from(FetchRun)).scalar_one() == runs_before

        # a `sources sync` must not erase it (D-066 + the new `consecutive_failures` key)
        from regthreads.config_loader import SourceConfig

        sources_repo.upsert_many(
            s,
            [
                SourceConfig(
                    key="sebi_rss", name="SEBI", source_type="regulator", issuer="SEBI", fetch_kind="rss",
                    url=FEED_URL, cadence_minutes=30, expected_max_gap_hours=48,
                )
            ],
        )  # fmt: skip
        s.commit()
        s.refresh(source)
        assert sources_repo.load_breaker(source) == (BREAKER_THRESHOLD, until)


def test_a_success_closes_the_breaker(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        sources_repo.save_breaker(s, source.id, 3, None)
        s.commit()
        s.refresh(source)

        def ok(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            return httpx.Response(200, content=feed())

        driver.run(s, source, client_for(httpx.MockTransport(ok)), data_dir=tmp_path)
        s.commit()
        s.refresh(source)
        assert sources_repo.load_breaker(source) == (0, None)
        assert "degraded_until" not in source.config


def test_skip_patterns_drop_hindi_urls_before_anything_is_downloaded(clean_db: Engine, tmp_path: Path) -> None:
    hindi = "https://www.sebi.gov.in/hindi/legal/circulars/sep-2026/x_1.html"
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests.append(str(request.url))
        return httpx.Response(200, content=feed(hindi, LANDING)) if str(request.url) == FEED_URL else page("English.")

    with Session(bind=clean_db) as s:
        report = driver.run(
            s, sebi_source(s, skip_url_patterns=["/hindi/"]), client_for(httpx.MockTransport(handler)), data_dir=tmp_path
        )
        assert (report.items_seen, report.items_new) == (1, 1)
        assert hindi not in requests


def test_a_run_never_ingests_more_than_the_cap(clean_db: Engine, tmp_path: Path) -> None:
    links = [LANDING.replace("100001", f"1000{n:02d}") for n in range(5)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=feed(*links)) if str(request.url) == FEED_URL else page("Body.")

    with Session(bind=clean_db) as s:
        source = sebi_source(s, max_new_per_run=2)
        client = client_for(httpx.MockTransport(handler))
        assert driver.run(s, source, client, data_dir=tmp_path).items_new == 2
        s.commit()
        assert driver.run(s, source, client, data_dir=tmp_path).items_new == 2  # the next run takes the next two


def test_a_missing_published_date_is_the_fetch_time_at_confidence_point_three(clean_db: Engine, tmp_path: Path) -> None:
    """F043: the driver owns the fallback, and the rules stage may revise it."""
    undated = (
        f"<rss><channel><item><title>No date</title><link>{LANDING}</link></item></channel></rss>".encode()
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=undated) if str(request.url) == FEED_URL else page("Body.")

    with Session(bind=clean_db) as s:
        driver.run(s, sebi_source(s), client_for(httpx.MockTransport(handler)), data_dir=tmp_path)
        event = s.execute(select(Event)).scalar_one()
        assert event.published_at_confidence == pytest.approx(0.3)
        assert abs((dt.datetime.now(dt.UTC) - event.published_at).total_seconds()) < 60


class _InlineAdapter:
    """An adapter whose listing carries the document (RBI's feed shape) and which must never download it."""

    key = "sebi_rss"

    def __init__(self) -> None:
        self.inner = base.get_adapter("sebi_rss")

    def list_items(self, client: PoliteClient, source: base.SourceView, run: base.RunState) -> list[ListingItem]:
        run.listing_request(client, source)
        return [
            ListingItem(
                title="Inline", url=LANDING, document_url=LANDING,
                published_at=dt.datetime(2026, 9, 23, tzinfo=dt.UTC), inline_body="<p>Inline body.</p>",
            )
        ]  # fmt: skip

    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str:
        raise AssertionError("an inline body must not be downloaded")

    def to_event_stub(self, item: ListingItem, raw: base.RawDocRef, source: base.SourceView) -> base.EventStub:
        assert self.inner is not None
        return self.inner.to_event_stub(item, raw, source)

    def doc_kind_for(self, item: ListingItem) -> object:
        return None


def test_an_inline_body_is_stored_without_a_second_request(clean_db: Engine, tmp_path: Path) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests.append(str(request.url))
        return httpx.Response(200, content=feed())

    adapter: SourceAdapter = _InlineAdapter()  # type: ignore[assignment]
    with Session(bind=clean_db) as s:
        report = driver.run(s, sebi_source(s), client_for(httpx.MockTransport(handler)), data_dir=tmp_path, adapter=adapter)
        assert report.items_new == 1
        raw = s.execute(select(RawDocument)).scalar_one()
        assert (tmp_path / raw.storage_path).read_bytes() == b"<p>Inline body.</p>"  # type: ignore[arg-type]
        assert requests == [FEED_URL]


def test_listing_metadata_reaches_an_event_that_arrived_through_another_source(clean_db: Engine, tmp_path: Path) -> None:
    """The RBI feed usually beats the index; the index's Meant For must still land on the event."""
    from regthreads.db.repo import fetch as fetch_repo

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        raw = RawDocument(source_id=source.id, url=LANDING, content_hash="h1", text="t", text_method="html")
        s.add(raw)
        s.flush()
        done = make_event(s, source, raw=raw, status="rules_done")  # type: ignore[arg-type]
        assert fetch_repo.attach_listing_metadata(s, LANDING, {"meant_for": "All NBFCs"}) == 1
        s.refresh(done)
        assert done.extraction_meta == {"fetch": {"meant_for": "All NBFCs"}}
        assert done.extraction_status.value == "pending"  # rules run again with the new hint
        # and it is write-once: a second attach finds `fetch` already set
        assert fetch_repo.attach_listing_metadata(s, LANDING, {"meant_for": "Someone else"}) == 0


def test_a_reviewed_event_never_gets_its_metadata_rewritten(clean_db: Engine) -> None:
    from regthreads.db.repo import fetch as fetch_repo

    with Session(bind=clean_db) as s:
        source = sebi_source(s)
        raw = RawDocument(source_id=source.id, url=LANDING, content_hash="h2", text="t", text_method="html")
        s.add(raw)
        s.flush()
        reviewed = make_event(s, source, raw=raw, status="reviewed")  # type: ignore[arg-type]
        assert fetch_repo.attach_listing_metadata(s, LANDING, {"meant_for": "x"}) == 0
        s.refresh(reviewed)
        assert reviewed.extraction_meta == {}
