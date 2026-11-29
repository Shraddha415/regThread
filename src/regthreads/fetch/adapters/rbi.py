"""RBI adapters (§4.3, issuer `RBI`): two RSS feeds, the circular index, and the drafts page.

Everything here was written against the saved responses in `tests/fixtures/rbi_*`, which
`docs/source-notes.md` (V1-V4) says were taken from the live site on 2026-09-24:

* The notification and press-release feeds put the **whole document** in ``<description>`` (a CDATA HTML
  table). That is the authoritative text, so it travels as ``ListingItem.inline_body`` and the landing page
  is not fetched. A description too short to be a document (< 200 characters of text) falls back to
  downloading the landing page. V5 (landing-page → PDF selectors) is therefore still open: it only matters
  for items that fall back, and for the index backfill.
* `Id=NNNNN` is the same number in the feed's `NotificationUser.aspx?Id=` link and the index's
  `BS_CircularIndexDisplay.aspx?Id=` link (checked against both fixtures: 13712 is RBI/2026-2027/269 in
  each), so the index builds the feed's URL and the two sources deduplicate on `raw_documents.url`.
* Dates are IST wall-clock with no zone, interpreted as Asia/Kolkata (§13.4-10).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from regthreads.db.models import DocKind
from regthreads.fetch.base import BaseAdapter, ListingItem, RunState, SourceView, register
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.rss import parse_feed, parse_feed_date
from regthreads.ist import ist_midnight
from regthreads.parse.html import html_to_text

#: A feed description shorter than this (in text) is a teaser, not the document.
MIN_INLINE_CHARS = 200
NOTIFICATION_PAGE = "https://www.rbi.org.in/scripts/NotificationUser.aspx?Id={id}&Mode=0"


def query_id(url: str, *names: str) -> str | None:
    """``Id`` / ``prid`` from a landing-page URL, case-insensitively."""
    query = {k.lower(): v for k, v in parse_qs(urlparse(url).query).items()}
    for name in names:
        if query.get(name.lower()):
            return query[name.lower()][0]
    return None


def doc_kind_from_title(title: str, default: DocKind) -> DocKind:
    low = title.lower()
    if "master direction" in low:
        return DocKind.MASTER_DIRECTION
    if "master circular" in low:
        return DocKind.MASTER_CIRCULAR
    if "frequently asked questions" in low or re.search(r"\bfaqs?\b", low):
        return DocKind.FAQ
    if re.search(r"\bdraft\b", low):
        return DocKind.DRAFT
    return default


class RbiRssAdapter(BaseAdapter):
    """`rbi_notifications` and `rbi_press_releases`."""

    def __init__(self, key: str, default_doc_kind: DocKind) -> None:
        self.key = key
        self.default_doc_kind = default_doc_kind

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        entries = parse_feed(resp.content)
        run.hash_listing([e.link for e in entries])
        items = []
        for e in entries:
            if not e.link or not e.title:
                continue
            body = e.body_html if len(html_to_text(e.body_html)) >= MIN_INLINE_CHARS else None
            items.append(
                ListingItem(
                    external_id=query_id(e.link, "Id", "prid") or e.guid,
                    title=e.title,
                    url=e.link,
                    document_url=e.link,
                    published_at=parse_feed_date(e.published),
                    inline_body=body,
                )
            )
        return items

    def doc_kind_for(self, item: ListingItem) -> DocKind | None:
        assert self.default_doc_kind is not None
        if self.default_doc_kind is DocKind.PRESS_RELEASE:
            return DocKind.PRESS_RELEASE
        return doc_kind_from_title(item.title, self.default_doc_kind)


def _cell_text(cell: Tag) -> str:
    return re.sub(r"\s+", " ", cell.get_text(" ").replace("\xa0", " ")).strip()


class RbiCircularIndexAdapter(BaseAdapter):
    """`rbi_circular_index`: authoritative metadata (circular number, department, *Meant For*).

    An index row has no body; the document is the same landing page the RSS links to. The row's other
    columns ride along in ``extra`` and become ``extraction_meta['fetch']`` on the event, where the rules
    read them (§4.3: *Meant For* is `applies_to_raw` at 0.9; *Department* is a relevance hint).
    """

    key = "rbi_circular_index"
    default_doc_kind = DocKind.CIRCULAR

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        items = self.parse_rows(resp.content, source)
        run.hash_listing([i.doc_url for i in items])
        return items

    def parse_rows(self, content: bytes, source: SourceView) -> list[ListingItem]:
        """The rows of one index page (the live page and every archived year share this markup)."""
        cfg = source.config
        soup = BeautifulSoup(content, "lxml")
        date_format = cfg.get("date_format", "%d.%m.%Y")
        items: list[ListingItem] = []
        for table in soup.select(cfg.get("table_selector", "table.tablebg")):
            for row in table.find_all("tr"):
                cells = row.find_all("td")
                link = row.select_one(cfg.get("row_link_selector", "td:first-child a.link2"))
                if len(cells) < 5 or link is None or not link.get("href"):
                    continue  # the header row (th) and any spacer rows
                href = str(link["href"])
                doc_id = query_id(href, "Id")
                number = link.get_text("\n").strip()
                try:
                    issued = dt.datetime.strptime(_cell_text(cells[1]), date_format).date()
                except ValueError:
                    issued = None
                meant_for = _cell_text(cells[4])
                extra: dict[str, Any] = {
                    "circular_number": re.sub(r"\s*\n\s*", "\n", number),
                    "department": _cell_text(cells[2]),
                }
                # §4.4 / source-notes V3: empty means *unknown*, never "all entities".
                if meant_for:
                    extra["meant_for"] = meant_for
                items.append(
                    ListingItem(
                        external_id=doc_id,
                        title=_cell_text(cells[3]),
                        url=urljoin(source.url, href),
                        document_url=NOTIFICATION_PAGE.format(id=doc_id) if doc_id else urljoin(source.url, href),
                        published_at=ist_midnight(issued) if issued else None,
                        extra=extra,
                    )
                )
        return items


class RbiDraftsAdapter(BaseAdapter):
    """`rbi_drafts`: a date-grouped table whose rows link a press-release page and a PDF."""

    key = "rbi_drafts"
    default_doc_kind = DocKind.DRAFT

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]:
        resp = run.listing_request(client, source)
        if resp.not_modified:
            return []
        cfg = source.config
        soup = BeautifulSoup(resp.content, "lxml")
        items: list[ListingItem] = []
        current: dt.date | None = None
        for table in soup.select(cfg.get("table_selector", "table.tablebg")):
            for row in table.find_all("tr"):
                header = row.select_one("td.tableheader")
                if header is not None:
                    try:
                        current = dt.datetime.strptime(_cell_text(header), "%b %d, %Y").date()
                    except ValueError:
                        current = None
                    continue
                link = row.select_one(cfg.get("row_link_selector", "a.link2"))
                if link is None or not link.get("href"):
                    continue
                pdf = next(
                    (str(a["href"]) for a in row.find_all("a", href=True) if str(a["href"]).lower().endswith(".pdf")),
                    None,
                )
                page = urljoin(source.url, str(link["href"]))
                items.append(
                    ListingItem(
                        external_id=query_id(page, "prid"),
                        title=_cell_text(link),
                        url=page,
                        document_url=urljoin(source.url, pdf) if pdf else page,
                        published_at=ist_midnight(current) if current else None,
                    )
                )
        run.hash_listing([i.doc_url for i in items])
        return items


register(RbiRssAdapter("rbi_notifications", DocKind.CIRCULAR))
register(RbiRssAdapter("rbi_press_releases", DocKind.PRESS_RELEASE))
register(RbiCircularIndexAdapter())
register(RbiDraftsAdapter())
