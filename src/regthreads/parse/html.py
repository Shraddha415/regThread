"""HTML -> text (§2.3: "trafilatura (article) or targeted selectors (regulator pages)").

Three paths, tried in this order:

1. a configured CSS selector (``config.body_selector``) — for regulator pages whose layout we know;
2. for a *fragment* (RBI's RSS ``<description>``, which is a bare ``<table>``) our own block-aware
   flattening, because trafilatura is built for whole articles and drops fragments;
3. for a whole page, trafilatura, falling back to the same flattening if it returns nothing.

Line structure is preserved on purpose: §5.3 finds the addressee block by *lines*
(``To,`` … ``Dear``/``Madam``), and a text blob with the newlines gone cannot be searched that way.
"""

from __future__ import annotations

import re

import trafilatura
from bs4 import BeautifulSoup, Tag, UnicodeDammit

_BLOCK = {
    "p", "div", "tr", "table", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "blockquote", "pre", "br", "hr", "thead", "tbody",
}  # fmt: skip
_JUNK = ("script", "style", "noscript", "nav", "header", "footer", "form")
_SPACES = re.compile(r"[ \t\r\f\v\xa0]+")


def _flatten(root: Tag | BeautifulSoup) -> str:
    for tag in root.find_all(_JUNK):
        tag.decompose()
    for tag in root.find_all(True):
        if tag.name in _BLOCK:
            tag.append("\n")
            if tag.name != "br":
                tag.insert(0, "\n")
        elif tag.name in {"td", "th"}:
            tag.append(" ")
    lines = (_SPACES.sub(" ", line).strip() for line in root.get_text("").splitlines())
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def is_fragment(markup: str) -> bool:
    head = markup[:1500].lower()
    return "<html" not in head and "<body" not in head


def html_to_text(markup: str | bytes, selector: str | None = None) -> str:
    if isinstance(markup, bytes):
        markup = UnicodeDammit(markup, ["utf-8", "windows-1252"]).unicode_markup or ""
    soup = BeautifulSoup(markup, "lxml")
    if selector:
        chosen: list[Tag]
        try:
            chosen = list(soup.select(selector))
        except Exception:  # an invalid selector in config must degrade to the default path, not crash
            chosen = []
        text = "\n".join(_flatten(node) for node in chosen).strip()
        if text:
            return text
    if is_fragment(markup):
        return _flatten(soup)
    extracted = trafilatura.extract(markup, include_comments=False, include_tables=True, favor_recall=True)
    if extracted and extracted.strip():
        return extracted.strip()
    body = soup.body or soup
    return _flatten(body)


def find_pdf_link(markup: str | bytes, base_url: str) -> str | None:
    """The PDF a landing page points at: ``<a href=*.pdf>``, ``<iframe|embed src>`` or ``<object data>``,
    including a viewer URL carrying it as ``?file=<url>`` (the form SEBI's landing pages are reported to
    use - **unverified**, V6 in docs/source-notes.md). The first match wins; ``None`` if there is none."""
    from urllib.parse import parse_qs, urljoin, urlparse

    if isinstance(markup, bytes):
        markup = UnicodeDammit(markup, ["utf-8", "windows-1252"]).unicode_markup or ""
    soup = BeautifulSoup(markup, "lxml")
    candidates: list[str] = []
    for tag, attr in (("a", "href"), ("iframe", "src"), ("embed", "src"), ("object", "data")):
        for node in soup.find_all(tag):
            value = node.get(attr)
            if isinstance(value, str) and value.strip():
                candidates.append(value.strip())
    for value in candidates:
        absolute = urljoin(base_url, value)
        parsed = urlparse(absolute)
        embedded = parse_qs(parsed.query).get("file")
        if embedded and embedded[0].lower().split("?")[0].endswith(".pdf"):
            return urljoin(base_url, embedded[0])
        if parsed.path.lower().endswith(".pdf"):
            return absolute
    return None
