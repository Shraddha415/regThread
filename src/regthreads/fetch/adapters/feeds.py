"""Editorial, newsroom and Reddit adapters (§4.3): feeds whose *bodies are never stored*.

What an adapter contributes here is only the list: a title, a link, a date and ``extra['feed_summary']`` - the
feed's own summary, stripped of markup and cut to 300 characters, which is the one thing that is kept as the
excerpt. The keyword gate (§5.5) is applied by the driver, which can read `keywords.yaml`; the article body is
fetched and held **in memory** by the driver and handed to the light LLM pass (§5.8). Nothing here ever reads an
author: Reddit's ``author`` is not parsed at all (§4.3, "Never store `author`").

The editorial feeds (Entrackr, Medianama, Finshots, ET) are real saved responses in `tests/fixtures/editorial_*`.
The Reddit and newsroom parsing is exercised on synthetic fixtures only: Reddit's robots.txt disallows everything
(V11), so those sources ship `enabled: false`.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from regthreads.db.models import DocKind
from regthreads.fetch.base import (
    BaseAdapter,
    EventStub,
    ListingItem,
    RawDocRef,
    RunState,
    SourceView,
    register_prefix,
)
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.rss import parse_feed, parse_feed_date
from regthreads.parse.html import html_to_text

EXCERPT_CHARS = 300


_SUBMITTED_BY = re.compile(r"(?:\s|&#32;|&nbsp;)*submitted\s+by\b.*$", re.IGNORECASE | re.DOTALL)
_HANDLE = re.compile(r"(?<![\w/])/?u/[A-Za-z0-9_-]{2,}")


def strip_author(markup: str) -> str:
    """Reddit puts "submitted by /u/NAME [link] [comments]" inside every post's feed content. The author is a private
    individual and is never stored or shown to the model (§4.3), so the tail and any stray handle go first."""
    return _HANDLE.sub("", _SUBMITTED_BY.sub("", markup))


def plain_excerpt(markup: str, limit: int = EXCERPT_CHARS) -> str:
    """Feed markup -> one line of text, at most ``limit`` characters."""
    return re.sub(r"\s+", " ", html_to_text(markup)).strip()[:limit]


class FeedAdapter(BaseAdapter):
    """Shared by editorial, newsroom and Reddit: list a feed, key events on ``{source_key}:{guid or link}``."""

    default_doc_kind: DocKind | None = DocKind.ARTICLE
    #: Reddit puts the whole post in the feed; an article feed only links to the page.
    inline = False

    def __init__(self, key: str) -> None:
        self.key = key

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        entries = [e for e in parse_feed(resp.content) if e.link and e.title]
        run.hash_listing([e.link for e in entries])
        return [self._item(e) for e in entries]

    def _item(self, entry) -> ListingItem:  # type: ignore[no-untyped-def]
        return ListingItem(
            external_id=entry.guid or entry.link,
            title=entry.title,
            url=entry.link,
            published_at=parse_feed_date(entry.published),
            extra={"feed_summary": plain_excerpt(entry.body_html)},
        )

    def to_event_stub(self, item: ListingItem, raw: RawDocRef, source: SourceView) -> EventStub:
        stub = super().to_event_stub(item, raw, source)
        # §5.0: "{source_key}:{feed guid or link}" - the guid, not the document URL
        return stub.model_copy(update={"dedup_key": f"{source.key}:{item.external_id or item.url}"})


class EditorialAdapter(FeedAdapter):
    default_doc_kind = DocKind.ARTICLE


class NewsroomAdapter(FeedAdapter):
    """A watchlist company's own feed. Text handled in memory; title, url, excerpt, summary are persisted."""

    default_doc_kind = DocKind.COMPANY_PR


class RedditAdapter(FeedAdapter):
    default_doc_kind = DocKind.POST
    inline = True

    def _item(self, entry) -> ListingItem:  # type: ignore[no-untyped-def]
        item = super()._item(entry)
        body = strip_author(entry.body_html)
        item.extra["feed_summary"] = plain_excerpt(body)
        match = re.search(r"/r/([^/]+)/", urlparse(entry.link).path + "/")
        item.extra["subreddit"] = match.group(1) if match else ""
        item.inline_body = body  # the post itself is the document; held in memory only
        return item


register_prefix("editorial_", EditorialAdapter)
register_prefix("newsroom_", NewsroomAdapter)
register_prefix("reddit_", RedditAdapter)
