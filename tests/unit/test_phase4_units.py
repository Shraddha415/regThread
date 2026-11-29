"""Phase 4 without a database: the BSE/Reddit/newsroom adapters on synthetic fixtures, feed discovery, the feature
groups, company matching. Every request goes to a MockTransport."""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest

from regthreads import features
from regthreads.config_loader import load_config
from regthreads.db.models import Company, DocKind, Event, SourceType
from regthreads.fetch import base
from regthreads.fetch.adapters.bse import BseAnnouncementsAdapter, FieldDrift
from regthreads.fetch.base import RawDocRef, RunState, SourceView
from regthreads.fetch.discover import find_feed_links
from regthreads.fetch.http import PoliteClient
from regthreads.link import companies
from tests.helpers import FIXTURES

SYNTHETIC_BSE = FIXTURES / "bse_announcements" / "synthetic" / "announcements.json"
SCRIPS = [{"code": "000000", "key": "example_payments"}]


def serve(body: bytes, content_type: str, seen: list[str] | None = None) -> PoliteClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(200, content=body, headers={"content-type": content_type})

    return PoliteClient(contact_email="test@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None)


def configured(key: str) -> SourceView:
    source = next(s for s in load_config().sources if s.key == key)
    return SourceView(
        id=1, key=key, source_type=SourceType(source.source_type), issuer=source.issuer, url=source.url,
        retention=str(source.retention), is_fact_source=source.is_fact_source, config={**source.config, "scrips": SCRIPS},
    )  # fmt: skip


# --------------------------------------------------------------------------- the switched-off sources stay off
def test_bse_and_every_reddit_source_ship_disabled() -> None:
    by_key = {s.key: s for s in load_config().sources}
    assert by_key["bse_announcements"].enabled is False
    reddit = [s for k, s in by_key.items() if k.startswith("reddit_")]
    assert reddit and all(s.enabled is False for s in reddit)
    assert all("author" in s.config["drop_fields"] for s in reddit)


# --------------------------------------------------------------------------- BSE
def test_bse_reads_the_synthetic_json_and_applies_the_deny_list() -> None:
    seen: list[str] = []
    client = serve(SYNTHETIC_BSE.read_bytes(), "application/json", seen)
    adapter = BseAnnouncementsAdapter()
    items = adapter.list_items(client, configured("bse_announcements"), RunState())
    assert [i.external_id for i in items] == ["SYN-0001", "SYN-0003"]  # "Trading Window" is on the deny-list
    first = items[0]
    assert first.document_url == "https://www.bseindia.com/xml-data/corpfiling/AttachLive/syn-0001.pdf"
    assert items[1].document_url is None  # no attachment named
    assert first.published_at is not None and first.published_at.utcoffset() is not None
    assert first.published_at.isoformat() == "2026-09-22T16:45:10+05:30"  # source dates are IST (§13.4-10)
    assert first.extra == {"company_key": "example_payments", "scrip": "000000", "category": "Company Update"}
    assert len(seen) == 1 and "strScrip=000000" in seen[0]  # one request per watchlist scrip


def test_bse_events_are_keyed_on_the_exchange_news_id() -> None:
    adapter = BseAnnouncementsAdapter()
    view = configured("bse_announcements")
    item = adapter.list_items(serve(SYNTHETIC_BSE.read_bytes(), "application/json"), view, RunState())[0]
    stub = adapter.to_event_stub(item, RawDocRef(url=item.doc_url, content_hash="h", mime=None), view)
    assert stub.dedup_key == "BSE:SYN-0001"


def test_bse_field_drift_fails_loudly_instead_of_producing_empty_events() -> None:
    rows = json.loads(SYNTHETIC_BSE.read_text())
    for row in rows["Table"]:
        row["NEWS_ID"] = row.pop("NEWSID")  # the id field was renamed upstream
    client = serve(json.dumps(rows).encode(), "application/json")
    with pytest.raises(FieldDrift, match="NEWSID"):
        BseAnnouncementsAdapter().list_items(client, configured("bse_announcements"), RunState())


def test_bse_answering_with_something_other_than_json_is_drift_too() -> None:
    client = serve(b"<html>Access denied</html>", "text/html")
    with pytest.raises(FieldDrift, match="not JSON"):
        BseAnnouncementsAdapter().list_items(client, configured("bse_announcements"), RunState())


# --------------------------------------------------------------------------- Reddit and newsroom
def test_reddit_items_never_carry_an_author() -> None:
    body = (FIXTURES / "reddit_indiainvestments" / "synthetic" / "feed.atom").read_bytes()
    assert b"synthetic_user_one" in body  # the author is in the feed, so its absence below means something
    adapter = base.get_adapter("reddit_indiainvestments")
    assert adapter is not None
    items = adapter.list_items(serve(body, "application/atom+xml"), configured("reddit_indiainvestments"), RunState())
    assert len(items) == 2
    assert items[0].extra["subreddit"] == "IndiaInvestments"
    assert items[0].inline_body and "NPCI" in items[0].inline_body  # the post is the document, held in memory
    assert "synthetic_user" not in "".join(i.model_dump_json() for i in items)
    stub = adapter.to_event_stub(items[0], RawDocRef(url=items[0].doc_url, content_hash="h", mime=None),
                                 configured("reddit_indiainvestments"))  # fmt: skip
    assert "synthetic_user" not in stub.model_dump_json()
    assert stub.dedup_key == "reddit_indiainvestments:t3_synaaa" and stub.doc_kind == DocKind.POST


def test_a_newsroom_feed_is_listed_with_a_company_pr_doc_kind() -> None:
    body = (FIXTURES / "newsroom_example" / "synthetic" / "feed.xml").read_bytes()
    adapter = base.get_adapter("newsroom_example")
    assert adapter is not None
    view = SourceView(
        id=2, key="newsroom_example", source_type=SourceType.COMPANY, issuer="Example", url="https://newsroom.example.invalid/feed",
        retention="excerpt", is_fact_source=True, config={},
    )  # fmt: skip
    [item] = adapter.list_items(serve(body, "application/rss+xml"), view, RunState())
    assert item.published_at == dt.datetime(2026, 9, 22, 4, 30, tzinfo=dt.UTC)  # 10:00 IST
    assert item.extra["feed_summary"].startswith("Example Payments has received RBI authorisation")
    stub = adapter.to_event_stub(item, RawDocRef(url=item.doc_url, content_hash="h", mime=None), view)
    assert stub.doc_kind == DocKind.COMPANY_PR


# --------------------------------------------------------------------------- discover-newsrooms (parsing only)
def test_feed_links_are_found_made_absolute_and_deduplicated() -> None:
    page = b"""<html><head>
      <link rel="alternate" type="application/rss+xml" href="/feed.xml">
      <link rel="alternate" type="application/atom+xml" href="https://example.invalid/atom">
      <link rel="alternate" type="application/rss+xml" href="/feed.xml">
      <link rel="alternate" type="text/html" href="/fr">
      <link rel="alternate" type="application/rss+xml" href="javascript:alert(1)">
      <link rel="stylesheet" href="/x.css"></head><body></body></html>"""
    assert find_feed_links(page, "https://news.example.invalid/press/") == [
        "https://news.example.invalid/feed.xml",
        "https://example.invalid/atom",
    ]
    assert find_feed_links(b"", "https://x.invalid/") == []


# --------------------------------------------------------------------------- feature groups
def test_every_switch_is_in_exactly_one_settings_group() -> None:
    grouped = [key for _id, _title, keys in features.GROUPS for key in keys]
    assert sorted(grouped) == sorted(f.key for f in features.REGISTRY)
    assert [title for _id, title, _ in features.GROUPS] == [
        "Collecting", "Reading documents", "Understanding them", "Connecting them", "Telling you about it", "Keeping watch",
        "The interface",
    ]  # fmt: skip


# --------------------------------------------------------------------------- company matching (§6.4)
def company(key: str, name: str, *aliases: str) -> Company:
    return Company(key=key, name=name, aliases=list(aliases), regulated_as=[], enabled=True)


def event(title: str, **fields: object) -> Event:
    values: dict[str, object] = {
        "title": title, "summary": None, "source_type": SourceType.EDITORIAL, "issuer": "Pub", "doc_kind": DocKind.ARTICLE,
        "extraction_meta": {},
    }  # fmt: skip
    return Event(**{**values, **fields})  # type: ignore[arg-type]


def test_an_alias_match_is_exact_and_a_model_only_mention_is_weaker() -> None:
    acme, zed = company("acme", "Acme Pay", "AcmePay"), company("zed", "Zed Finance")
    exact = companies.match_companies(event("AcmePay raises a round"), [acme, zed])
    assert [(c.key, relation, conf) for c, relation, conf, _ in exact] == [("acme", "mentioned", 0.9)]
    named_by_model = event("A lender in the news", extraction_meta={"light": {"mentions_companies": ["Zed Finance"]}})
    [(c, relation, conf, why)] = companies.match_companies(named_by_model, [acme, zed])
    assert (c.key, relation, conf, why) == ("zed", "mentioned", 0.7, "model")
    assert companies.match_companies(event("Acmepaycheck is not the same word"), [acme]) == []  # word boundaries


def test_a_filing_names_its_filer_and_a_penalty_press_release_names_the_affected_company() -> None:
    acme = company("acme", "Acme Pay")
    filing = event(
        "Intimation of an order", source_type=SourceType.EXCHANGE, issuer="BSE", doc_kind=DocKind.EXCHANGE_FILING,
        extraction_meta={"fetch": {"company_key": "acme"}},
    )  # fmt: skip
    assert [(r, c) for _, r, c, _ in companies.match_companies(filing, [acme])] == [("filer", 1.0)]
    press = event(
        "Monetary penalty on Acme Pay", source_type=SourceType.REGULATOR, issuer="RBI", doc_kind=DocKind.PRESS_RELEASE
    )
    assert {r for _, r, _, _ in companies.match_companies(press, [acme])} == {"mentioned", "affected"}


# --------------------------------------------------------------------------- digest text safety
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.invalid/a b", "https://example.invalid/a%20b"),
        ("https://example.invalid/x)(y", "https://example.invalid/x%29%28y"),
        ("HTTP://example.invalid/", "HTTP://example.invalid/"),
        ("javascript:alert(1)", "#"),
        ("data:text/html,<b>", "#"),
        ("", "#"),
    ],
)
def test_only_http_links_reach_a_digest_and_they_cannot_close_the_link(raw: str, expected: str) -> None:
    from regthreads.digest.render import safe_url

    assert safe_url(raw) == expected


def test_external_text_cannot_open_a_tag_or_break_the_link_syntax() -> None:
    from regthreads.digest.render import body_html, md_escape

    html = body_html(f"- [{md_escape('<img src=x onerror=1> *bold* [x](y)')}](https://e.invalid/)")
    assert "<img" not in html and "<em>" not in html and "&lt;img" in html
