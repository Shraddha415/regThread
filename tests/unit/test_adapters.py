"""RBI and SEBI adapters against the saved live responses (§4.3). Every request goes to a MockTransport."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest

from regthreads.db.models import DocKind, SourceType
from regthreads.fetch import base
from regthreads.fetch.base import RawDocRef, RunState, SourceView
from regthreads.fetch.http import PoliteClient
from tests.helpers import FIXTURES, routed_transport

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def view(key: str, url: str, **config: object) -> SourceView:
    return SourceView(
        id=1, key=key, source_type=SourceType.REGULATOR, issuer=key.split("_")[0].upper(), url=url,
        retention="full", is_fact_source=True, config=dict(config),
    )  # fmt: skip


def serve(url: str, fixture: str, content_type: str, seen: list[str] | None = None, headers: dict[str, str] | None = None) -> PoliteClient:
    body = (FIXTURES / fixture).read_bytes()
    response = httpx.Response(200, content=body, headers={"content-type": content_type, **(headers or {})})
    return PoliteClient(
        contact_email="test@example.invalid", transport=routed_transport({url: response}, seen), sleep=lambda s: None
    )


# --------------------------------------------------------------------------- registry
def test_every_phase_1_source_has_an_adapter_and_each_key_is_unique() -> None:
    keys = set(base.registered_keys())
    assert {"rbi_notifications", "rbi_press_releases", "rbi_circular_index", "rbi_drafts", "sebi_rss"} <= keys
    assert base.get_adapter("npci_upi") is not None  # Phase 2 (disabled in config)
    assert base.get_adapter("reddit_fintech") is not None  # Phase 4 (prefix-registered, source stays disabled)
    assert base.get_adapter("bse_announcements") is not None


def test_registering_twice_is_an_error() -> None:
    adapter = base.get_adapter("sebi_rss")
    assert adapter is not None
    with pytest.raises(ValueError, match="registered twice"):
        base.register(adapter)


# --------------------------------------------------------------------------- RBI RSS
URL_N = "https://www.rbi.org.in/notifications_rss.xml"


def test_rbi_notifications_items_carry_their_body_and_an_ist_date() -> None:
    seen: list[str] = []
    client = serve(URL_N, "rbi_notifications/listing.xml", "text/xml", seen)
    adapter = base.get_adapter("rbi_notifications")
    assert adapter is not None
    run = RunState()
    items = adapter.list_items(client, view("rbi_notifications", URL_N), run)

    assert len(items) == 10
    first = items[0]
    assert first.external_id == "13712"
    assert first.url == first.document_url == "https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=13712&Mode=0"
    assert first.published_at == dt.datetime(2026, 9, 23, 16, 55, tzinfo=IST)
    assert first.inline_body and "RBI/2026-2027/269" in first.inline_body
    assert run.http_status == 200 and run.listing_hash
    # the adapter did no I/O except the listing request (plus robots.txt)
    assert [u for u in seen if not u.endswith("/robots.txt")] == [URL_N]


def test_rbi_doc_kind_follows_the_title() -> None:
    adapter = base.get_adapter("rbi_notifications")
    assert adapter is not None
    cases = {
        "Master Direction - Digital Payment Security Controls": DocKind.MASTER_DIRECTION,
        "Master Circular on Credit Cards": DocKind.MASTER_CIRCULAR,
        "FAQs on Prepaid Payment Instruments": DocKind.FAQ,
        "Draft Directions on KYC": DocKind.DRAFT,
        "Novation of OTC Derivative Contracts": DocKind.CIRCULAR,
    }
    for title, kind in cases.items():
        assert adapter.doc_kind_for(base.ListingItem(title=title, url="https://x.invalid/")) == kind


def test_rbi_press_release_items() -> None:
    url = "https://www.rbi.org.in/pressreleases_rss.xml"
    adapter = base.get_adapter("rbi_press_releases")
    assert adapter is not None
    items = adapter.list_items(
        serve(url, "rbi_press_releases/listing.xml", "text/xml"), view("rbi_press_releases", url), RunState()
    )
    assert len(items) == 10
    assert items[0].external_id == "63652"
    assert all(adapter.doc_kind_for(i) is DocKind.PRESS_RELEASE for i in items)
    # even a press release titled "Draft ..." stays a press release
    assert adapter.doc_kind_for(base.ListingItem(title="Draft something", url="https://x.invalid/")) is DocKind.PRESS_RELEASE


def test_a_teaser_description_falls_back_to_downloading_the_landing_page() -> None:
    feed = (
        b"<rss><channel><item><title>T</title><link>https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=1&amp;Mode=0"
        b"</link><description>short</description><pubDate>Wed, 23 Sep 2026 16:55:00</pubDate></item></channel></rss>"
    )
    client = PoliteClient(
        contact_email="test@example.invalid",
        transport=routed_transport({URL_N: httpx.Response(200, content=feed)}),
        sleep=lambda s: None,
    )
    adapter = base.get_adapter("rbi_notifications")
    assert adapter is not None
    (item,) = adapter.list_items(client, view("rbi_notifications", URL_N), RunState())
    assert item.inline_body is None


def test_the_listing_request_is_conditional_and_a_304_ends_the_run() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        requests.append(request)
        return httpx.Response(304)

    client = PoliteClient(
        contact_email="test@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    adapter = base.get_adapter("rbi_notifications")
    assert adapter is not None
    run = RunState(prev_etag='"abc"', prev_last_modified="Wed, 23 Sep 2026 10:00:00 GMT")
    assert adapter.list_items(client, view("rbi_notifications", URL_N), run) == []
    assert run.not_modified and run.http_status == 304
    assert requests[0].headers["if-none-match"] == '"abc"'
    assert requests[0].headers["if-modified-since"] == "Wed, 23 Sep 2026 10:00:00 GMT"


# --------------------------------------------------------------------------- circular index
URL_I = "https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx"
INDEX_CFG = {
    "table_selector": "table.tablebg",
    "row_link_selector": "td:first-child a.link2",
    "date_format": "%d.%m.%Y",
}


def test_circular_index_rows_become_items_with_listing_metadata() -> None:
    adapter = base.get_adapter("rbi_circular_index")
    assert adapter is not None
    items = adapter.list_items(
        serve(URL_I, "rbi_circular_index/listing.html", "text/html"), view("rbi_circular_index", URL_I, **INDEX_CFG), RunState()
    )
    assert len(items) == 21
    first = items[0]
    assert first.external_id == "13712"
    assert first.title.startswith("Exim Bank")
    # the index and the feed share the document id, so they share the document URL (dedup on raw_documents.url)
    assert first.document_url == "https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=13712&Mode=0"
    assert first.published_at == dt.datetime(2026, 9, 23, tzinfo=IST)
    assert first.extra["circular_number"] == "RBI/2026-2027/269\nA.P. (DIR Series) Circular No. 22"
    assert first.extra["department"] == "Foreign Exchange Department"
    assert "meant_for" not in first.extra  # an empty cell is unknown, never "everyone" (V3)

    with_meant_for = next(i for i in items if i.external_id == "13706")
    assert with_meant_for.extra["meant_for"] == "All Eligible Market Participants"


def test_circular_index_has_no_header_or_blank_rows_among_its_items() -> None:
    adapter = base.get_adapter("rbi_circular_index")
    assert adapter is not None
    items = adapter.list_items(
        serve(URL_I, "rbi_circular_index/listing.html", "text/html"), view("rbi_circular_index", URL_I, **INDEX_CFG), RunState()
    )
    assert all(i.external_id and i.title and i.published_at for i in items)
    assert len({i.external_id for i in items}) == len(items)


# --------------------------------------------------------------------------- drafts
URL_D = "https://www.rbi.org.in/scripts/DraftNotificationsGuildelines.aspx"


def test_drafts_pair_each_row_with_its_pdf_and_the_date_header_above_it() -> None:
    adapter = base.get_adapter("rbi_drafts")
    assert adapter is not None
    items = adapter.list_items(
        serve(URL_D, "rbi_drafts/listing.html", "text/html"),
        view("rbi_drafts", URL_D, table_selector="table.tablebg", row_link_selector="a.link2"),
        RunState(),
    )
    assert len(items) >= 3
    first = items[0]
    assert first.external_id == "63587"
    assert first.url == "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=63587"
    assert first.document_url and first.document_url.lower().endswith(".pdf")
    assert first.published_at == dt.datetime(2026, 9, 11, tzinfo=IST)
    assert items[2].published_at == dt.datetime(2026, 8, 7, tzinfo=IST)  # the date header above it, not the first
    assert all(adapter.doc_kind_for(i) is DocKind.DRAFT for i in items)


# --------------------------------------------------------------------------- SEBI
URL_S = "https://www.sebi.gov.in/sebirss.xml"
SEBI_CFG = {
    "doc_kind_by_path": {
        "/legal/circulars/": "circular",
        "/legal/master-circulars/": "master_circular",
        "/media-and-notifications/press-releases/": "press_release",
        "/enforcement/orders/": "order",
        "/enforcement/recovery-proceedings/": "order",
    }
}


def test_sebi_items_map_their_url_path_to_a_doc_kind() -> None:
    adapter = base.get_adapter("sebi_rss")
    assert adapter is not None
    items = adapter.list_items(
        serve(URL_S, "sebi_rss/listing.xml", "text/xml"), view("sebi_rss", URL_S, **SEBI_CFG), RunState()
    )
    assert len(items) == 30
    kinds = {adapter.doc_kind_for(i) for i in items}
    assert kinds == {DocKind.ORDER, DocKind.PRESS_RELEASE}
    first = items[0]
    assert first.external_id == "104676"
    assert first.published_at == dt.datetime(2026, 9, 23, tzinfo=IST)
    assert first.document_url is None and first.doc_url == first.url  # the landing page is the document


def test_an_unmapped_sebi_path_leaves_doc_kind_null() -> None:
    adapter = base.get_adapter("sebi_rss")
    assert adapter is not None
    adapter.list_items(serve(URL_S, "sebi_rss/listing.xml", "text/xml"), view("sebi_rss", URL_S, **SEBI_CFG), RunState())
    assert adapter.doc_kind_for(base.ListingItem(title="x", url="https://www.sebi.gov.in/somewhere/else/x.html")) is None


# --------------------------------------------------------------------------- stub
def test_the_stub_is_keyed_on_source_and_document_url_and_has_the_fetch_metadata() -> None:
    adapter = base.get_adapter("rbi_circular_index")
    assert adapter is not None
    item = base.ListingItem(
        title="T",
        url="https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx?Id=5",
        document_url="https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=5&Mode=0",
        published_at=dt.datetime(2026, 9, 23, tzinfo=IST),
        extra={"department": "Department of Regulation"},
    )
    stub = adapter.to_event_stub(
        item, RawDocRef(url=item.doc_url, content_hash="h"), view("rbi_circular_index", URL_I, **INDEX_CFG)
    )
    assert stub.dedup_key == "rbi_circular_index:https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=5&Mode=0"
    assert stub.extraction_meta == {"fetch": {"department": "Department of Regulation"}}
    assert stub.doc_kind is DocKind.CIRCULAR and stub.is_fact_source
    assert stub.pdf_url is None


def test_a_pdf_document_url_becomes_pdf_url() -> None:
    adapter = base.get_adapter("rbi_drafts")
    assert adapter is not None
    item = base.ListingItem(
        title="T", url="https://x.invalid/p?prid=1", document_url="https://rbidocs.rbi.org.in/rdocs/a/PR1.PDF",
        published_at=dt.datetime(2026, 9, 23, tzinfo=IST),
    )  # fmt: skip
    stub = adapter.to_event_stub(item, RawDocRef(url=item.doc_url, content_hash="h"), view("rbi_drafts", URL_D))
    assert stub.pdf_url == "https://rbidocs.rbi.org.in/rdocs/a/PR1.PDF"
