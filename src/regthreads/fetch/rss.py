"""RSS 2.0 / Atom parsing for the feed-based sources (§4.3).

Why not `feedparser`: it parses a zone-less `pubDate` as UTC, but RBI's feeds publish IST wall-clock
times with no zone (``Wed, 23 Sep 2026 16:55:00``), so every RBI document would land 5½ hours early. It
also sanitises the HTML in ``<description>``, which for RBI *is* the circular. lxml, with entity
resolution and network access off, gives the text untouched and lets us apply §13.4-10 ourselves:
source dates are read as Asia/Kolkata.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import re
from dataclasses import dataclass

from lxml import etree

from regthreads.ist import IST, localize_ist


@dataclass(frozen=True)
class FeedEntry:
    guid: str | None
    title: str
    link: str
    published: str | None
    body_html: str


_MONTHS = {
    m: i
    for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)
}
# SEBI writes ``23 Sep, 2026 +0530``, which is not RFC 822 (a comma after the month).
_LOOSE_DATE = re.compile(
    r"(?P<d>\d{1,2})\s+(?P<m>[A-Za-z]{3})[a-z]*,?\s+(?P<y>\d{4})(?:\s+(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?)?"
    r"(?:\s*(?P<sign>[+-])(?P<oh>\d{2}):?(?P<om>\d{2}))?"
)


def parse_feed_date(raw: str | None) -> dt.datetime | None:
    """A feed date as an aware datetime; a missing zone means IST. ``None`` if it cannot be read."""
    if not raw or not raw.strip():
        return None
    raw = raw.strip()
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is not None:
        # parsedate_to_datetime returns a naive value for "-0000"/no zone; both mean "not stated" here.
        return localize_ist(parsed)
    match = _LOOSE_DATE.search(raw)
    if match and match["m"].lower() in _MONTHS:
        tz: dt.tzinfo = IST
        if match["sign"]:
            offset = dt.timedelta(hours=int(match["oh"]), minutes=int(match["om"]))
            tz = dt.timezone(offset if match["sign"] == "+" else -offset)
        return dt.datetime(
            int(match["y"]),
            _MONTHS[match["m"].lower()],
            int(match["d"]),
            int(match["h"] or 0),
            int(match["mi"] or 0),
            int(match["s"] or 0),
            tzinfo=tz,
        )
    try:  # ISO 8601 (Atom)
        return localize_ist(dt.datetime.fromisoformat(raw.replace("Z", "+00:00")))
    except ValueError:
        return None


def _local(el: etree._Element) -> str:
    tag = el.tag
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _text(parent: etree._Element, *names: str) -> str | None:
    for child in parent:
        if _local(child) in names and child.text and child.text.strip():
            return str(child.text).strip()
    return None


def parse_feed(content: bytes) -> list[FeedEntry]:
    """Every ``<item>`` / ``<entry>``, in feed order. Malformed XML yields what could be recovered."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=False)
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError:
        return []
    if root is None:
        return []
    out: list[FeedEntry] = []
    for el in root.iter():
        if _local(el) not in {"item", "entry"}:
            continue
        link = _text(el, "link") or ""
        if not link:
            for child in el:
                if _local(child) == "link" and child.get("href"):
                    link = child.get("href", "")
                    break
        out.append(
            FeedEntry(
                guid=_text(el, "guid", "id"),
                title=html.unescape(_text(el, "title") or "").strip(),
                link=link.strip(),
                published=_text(el, "pubDate", "published", "updated", "date"),
                body_html=_text(el, "description", "content", "summary") or "",
            )
        )
    return out
