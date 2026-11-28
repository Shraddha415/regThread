"""SEBI adapter (§4.3, issuer `SEBI`): one RSS feed covering circulars, press releases and orders.

The feed carries only a title, a link and a date-only ``pubDate`` (``23 Sep, 2026 +0530``); the document
is the landing page, downloaded by the driver. `doc_kind` comes from the URL path
(`config.doc_kind_by_path`). The landing page's body selector is still a VERIFY item (V6 is PARTIAL in
`docs/source-notes.md`), so `parse/html.py` falls back to trafilatura when `config.body_selector` matches
nothing, and the PDF link on the landing page is not captured yet (`pdf_url` stays NULL for SEBI).
"""

from __future__ import annotations

from urllib.parse import urlparse

from regthreads.db.models import DocKind
from regthreads.fetch.base import BaseAdapter, ListingItem, RunState, SourceView, register
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.rss import parse_feed, parse_feed_date


class SebiRssAdapter(BaseAdapter):
    key = "sebi_rss"
    default_doc_kind = DocKind.CIRCULAR

    def __init__(self) -> None:
        self._by_path: dict[str, DocKind] = {}

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        self._by_path = {p: DocKind(k) for p, k in source.config.get("doc_kind_by_path", {}).items()}
        entries = parse_feed(resp.content)
        # The channel's own <link> is the feed URL; it is not an item.
        entries = [e for e in entries if e.link and e.link != source.url]
        run.hash_listing([e.link for e in entries])
        return [
            ListingItem(
                external_id=_sebi_id(e.link),
                title=e.title,
                url=e.link,
                published_at=parse_feed_date(e.published),
            )
            for e in entries
            if e.title
        ]

    def doc_kind_for(self, item: ListingItem) -> DocKind | None:
        path = urlparse(item.url).path
        for prefix, kind in self._by_path.items():
            if path.startswith(prefix):
                return kind
        return None  # unmapped path: leave NULL rather than guess (§4.3 says these need a VERIFY)


def _sebi_id(url: str) -> str | None:
    """The trailing ``_104676`` of ``…-the-matter-of-x_104676.html`` is SEBI's own document number."""
    stem = urlparse(url).path.rsplit("/", 1)[-1].removesuffix(".html")
    tail = stem.rsplit("_", 1)[-1]
    return tail if tail.isdigit() else None


register(SebiRssAdapter())
