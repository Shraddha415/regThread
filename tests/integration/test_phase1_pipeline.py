"""Phase 1 Definition of Done: fixtures -> fetch (MockTransport) -> parse -> rules -> citations, then again.

Nothing here touches a real site. RBI's two feeds and both listing pages are the saved live responses in
`tests/fixtures/`. What the fixtures cannot supply — the landing pages for items that are only in the
circular index, the draft PDFs, SEBI's landing pages — is generated here and is **synthetic**: the live
selectors for those are still unverified (docs/source-notes.md V5/V6), which is exactly why the tests
serve them from a mock and not from a site.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import pipeline
from regthreads.db.models import (
    Event,
    EventLink,
    ExtractionStatus,
    FetchRun,
    LinkType,
    PendingReference,
    RawDocument,
    ReferenceAlias,
    RunStatus,
)
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.service import fetch_source
from tests.helpers import FIXTURES, make_pdf
from tests.integration.conftest import SessionFactory

pytestmark = pytest.mark.integration

SOURCES = ["rbi_notifications", "rbi_press_releases", "rbi_circular_index", "rbi_drafts", "sebi_rss"]
FEEDS = {
    "https://www.rbi.org.in/notifications_rss.xml": ("rbi_notifications/listing.xml", "text/xml"),
    "https://www.rbi.org.in/pressreleases_rss.xml": ("rbi_press_releases/listing.xml", "text/xml"),
    "https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx": ("rbi_circular_index/listing.html", "text/html"),
    "https://www.rbi.org.in/scripts/DraftNotificationsGuildelines.aspx": ("rbi_drafts/listing.html", "text/html"),
    "https://www.sebi.gov.in/sebirss.xml": ("sebi_rss/listing.xml", "text/xml"),
}
PADDING = (
    "The Reserve Bank of India has reviewed the existing instructions and, in exercise of the powers conferred "
    "under the relevant statutes, has decided to issue the following directions to the regulated entities. "
) * 4
INDEX_ROW = re.compile(r'href="BS_CircularIndexDisplay\.aspx\?Id=(\d+)">([^<]*)<BR>([^<]*)</td>', re.IGNORECASE)


def _index_numbers() -> dict[str, tuple[str, str]]:
    html = (FIXTURES / "rbi_circular_index/listing.html").read_text(encoding="utf-8", errors="replace")
    return {i: (a.strip(), b.strip()) for i, a, b in INDEX_ROW.findall(html)}


class FakeSites:
    """Answers every request the five sources make; anything else is a 404 that fails the test."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.index = _index_numbers()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        self.requests.append(url)
        if url in FEEDS:
            name, ctype = FEEDS[url]
            return httpx.Response(200, content=(FIXTURES / name).read_bytes(), headers={"content-type": ctype})
        if url.startswith("https://rbidocs.rbi.org.in/"):
            n = len([u for u in self.requests if u.startswith("https://rbidocs.rbi.org.in/")])
            body = (
                f"Draft Directions on Subject {n}\nThe Reserve Bank invites comments on the draft directions "
                f"by October 15, 2026.\n{PADDING}\nAjit Prasad\nPress Release: 2026-2027/{2000 + n}"
            )
            return httpx.Response(200, content=make_pdf(body), headers={"content-type": "application/pdf"})
        if "NotificationUser.aspx" in url:
            doc_id = re.search(r"Id=(\d+)", url).group(1)  # type: ignore[union-attr]
            rbi_ref, dept_ref = self.index[doc_id]
            cites = (
                " This circular should be read with RBI/2026-2027/269 dated September 23, 2026 and with "
                "Press Release 2026-2027/1106 dated September 11, 2026."
            )
            html = (
                f"<html><body><p>{rbi_ref}</p><p>{dept_ref}</p><p>September 18, 2026</p>"
                "<p>All Scheduled Commercial Banks</p><p>Madam/Sir</p>"
                f"<p>Know Your Customer norms for payment aggregators. {PADDING}</p><p>{cites}</p></body></html>"
            )
            return httpx.Response(200, content=html.encode(), headers={"content-type": "text/html"})
        if url.startswith("https://www.sebi.gov.in/"):
            html = (
                "<html><body><div class='circular-body'><p>Order in the matter of a broker.</p>"
                f"<p>{PADDING}</p></div></body></html>"
            )
            return httpx.Response(200, content=html.encode(), headers={"content-type": "text/html"})
        return httpx.Response(404, text=f"no route for {url}")


@pytest.fixture
def world(synced_db: Engine, factory: SessionFactory, tmp_path: Path) -> tuple[FakeSites, PoliteClient, Path, Engine]:
    sites = FakeSites()
    client = PoliteClient(
        contact_email="test@example.invalid", transport=httpx.MockTransport(sites), sleep=lambda s: None
    )
    return sites, client, tmp_path, synced_db


def fetch_all(client: PoliteClient, data_dir: Path, factory: SessionFactory) -> dict[str, tuple[str, int, int]]:
    out = {}
    for key in SOURCES:
        report = fetch_source(key, client=client, data_dir=data_dir, session_factory=factory)
        out[key] = (report.status, report.items_seen, report.items_new)
    return out


def counts(engine: Engine) -> dict[str, int]:
    with Session(bind=engine) as s:
        return {
            model.__tablename__: s.execute(select(func.count()).select_from(model)).scalar_one()
            for model in (Event, RawDocument, EventLink, ReferenceAlias, PendingReference)
        }


def test_fixtures_to_citations_and_a_second_run_creates_nothing(
    world: tuple[FakeSites, PoliteClient, Path, Engine], factory: SessionFactory
) -> None:
    _sites, client, data_dir, bind = world

    # ---------------------------------------------------------------- first pass
    first = fetch_all(client, data_dir, factory)
    assert first["rbi_notifications"] == ("ok", 10, 10)
    assert first["rbi_press_releases"] == ("ok", 10, 10)
    assert first["sebi_rss"] == ("ok", 30, 30)
    assert first["rbi_drafts"][0] == "ok" and first["rbi_drafts"][2] >= 3
    # the index lists documents the feed already delivered: only the rest are new
    status, seen, new = first["rbi_circular_index"]
    assert status == "ok" and seen == 21 and 0 < new < seen

    report = pipeline.tick(data_dir=data_dir, session_factory=factory)
    assert report.ok, report.errors
    assert report.ran == [
        "parse", "extract_rules", "link_citations", "link_companies", "announcement_pairing", "similarity_links",
        "thread",
    ]  # no model and no embedder configured: the llm, embed and summary stages skip  # fmt: skip

    with Session(bind=bind) as s:
        events = list(s.execute(select(Event)).scalars())
        assert all(e.extraction_status in (ExtractionStatus.RULES_DONE, ExtractionStatus.SKIPPED) for e in events), {
            e.extraction_status for e in events
        }
        assert s.execute(select(func.count()).select_from(RawDocument).where(RawDocument.text.is_(None))).scalar_one() == 0

        by_ref = {e.reference_number: e for e in events if e.reference_number}
        # DoD: reference_number parsed for >= 95 % of the regulator circulars and press releases
        addressed = [e for e in events if e.issuer == "RBI" and e.doc_kind and e.doc_kind.value in ("circular", "press_release")]
        assert addressed
        assert sum(1 for e in addressed if e.reference_number) / len(addressed) >= 0.95
        # events were re-keyed to the reference form (§5.0)
        assert by_ref["RBI/2026-27/269"].dedup_key == "RBI:RBI/2026-27/269"
        assert by_ref["RBI-PR/2026-27/1174"].dedup_key == "RBI:RBI-PR/2026-27/1174"
        # the departmental number is an alias, so a later citation of that form resolves
        assert "DOR.MRG.REC.NO.232/00-00-017/2026-27" in by_ref["RBI/2026-27/268"].reference_aliases
        assert (
            s.execute(
                select(ReferenceAlias.event_id).where(ReferenceAlias.alias == "DOR.MRG.REC.NO.232/00-00-017/2026-27")
            ).scalar_one()
            == by_ref["RBI/2026-27/268"].id
        )
        # the feed's index metadata arrived: Meant For -> applies_to_raw
        assert by_ref["RBI/2026-27/263"].applies_to_raw == "All Eligible Market Participants"
        # the SEBI orders are `other`, stored and searchable but not fintech
        sebi = [e for e in events if e.issuer == "SEBI"]
        assert len(sebi) == 30 and all(e.verticals and e.verticals[0].value == "other" for e in sebi)
        # citations: the index-only circulars cite 269 (resolved) and a press release we do not hold (pending)
        cites = s.execute(
            select(EventLink).where(EventLink.link_type == LinkType.CITES, EventLink.dst_event_id == by_ref["RBI/2026-27/269"].id)
        ).scalars().all()
        assert len(cites) >= 1
        assert all(link.confidence == 0.95 and link.origin.value == "rule" for link in cites)
        pending = s.execute(select(PendingReference).where(PendingReference.resolved_event_id.is_(None))).scalars().all()
        assert any(p.cited_ref == "RBI-PR/2026-27/1106" for p in pending)

    # ---------------------------------------------------------------- second pass: no new rows
    before = counts(bind)
    with Session(bind=bind) as s:
        runs_before = s.execute(select(func.count()).select_from(FetchRun)).scalar_one()

    second = fetch_all(client, data_dir, factory)
    assert all(new == 0 for _, _, new in second.values()), second
    assert all(status in ("ok", "skipped") for status, _, _ in second.values())
    report = pipeline.tick(data_dir=data_dir, session_factory=factory)
    assert report.ok, report.errors

    assert counts(bind) == before
    with Session(bind=bind) as s:
        # the run log is the one table that is *meant* to grow: one row per source per run
        assert s.execute(select(func.count()).select_from(FetchRun)).scalar_one() == runs_before + len(SOURCES)
        assert s.execute(select(func.count()).select_from(FetchRun).where(FetchRun.status == RunStatus.ERROR)).scalar_one() == 0
