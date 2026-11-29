"""``regthreads sources discover-newsrooms``: look for RSS/Atom feed links on a page (§4.3 newsroom adapters).

Pure parsing lives here so it is testable offline; the CLI command does the one polite fetch per page and is never
run by tests or by the build agent (hard rule: no live network).
"""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

from lxml import html

FEED_TYPES = {"application/rss+xml", "application/atom+xml", "application/feed+json"}


def find_feed_links(page: bytes, base_url: str) -> list[str]:
    """Absolute http(s) URLs of the feeds a page advertises with ``<link rel="alternate" type=...>``."""
    if not page.strip():
        return []
    doc = html.fromstring(page)
    found: list[str] = []
    for link in doc.iter("link"):
        rel = (link.get("rel") or "").lower().split()
        if "alternate" not in rel or (link.get("type") or "").lower() not in FEED_TYPES:
            continue
        href = link.get("href")
        if not href:
            continue
        absolute = urljoin(base_url, href.strip())
        if urlparse(absolute).scheme in {"http", "https"} and absolute not in found:
            found.append(absolute)
    return found
