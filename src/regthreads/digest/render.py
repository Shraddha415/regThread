"""Render a digest: Jinja2 -> Markdown (§8.1), then `markdown` -> HTML wrapped in an inline-CSS page."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from pathlib import Path

import markdown
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from regthreads.digest.build import DigestData, as_context
from regthreads.ist import to_ist_date

TEMPLATES = Path(__file__).parent / "templates"
_MD_SPECIAL = re.compile(r"([\[\]\\`*_{}#!])")
_LEAD_MARKER = re.compile(r"^(?:([-+])|(\d+)\.)")
_URL_UNSAFE = re.compile(r"[\s()<>\"'`\\]")


def md_escape(text: str) -> str:
    """External text (a title, a feed summary, a model's summary) goes into Markdown that becomes HTML and a
    Telegram message: neither ``[`` nor ``*`` may break the syntax around it, and ``<`` may never start a tag."""
    one_line = " ".join((text or "").split())  # no newline, so no heading, list or paragraph can start inside it
    escaped = _MD_SPECIAL.sub(r"\\\1", one_line.replace("<", "&lt;").replace(">", "&gt;"))
    return _LEAD_MARKER.sub(lambda m: f"\\{m.group(1)}" if m.group(1) else f"{m.group(2)}\\.", escaped)


def safe_url(url: str) -> str:
    """Only http(s) links are ever written into a digest; anything else (``javascript:``, ``data:``) becomes ``#``."""
    if not re.match(r"https?://", (url or "").strip(), re.IGNORECASE):
        return "#"
    return _URL_UNSAFE.sub(lambda m: f"%{ord(m.group()):02X}", url.strip())


def _labels(codes: Iterable[str], names: dict[str, str]) -> str:
    return ", ".join(md_escape(names.get(c, c)) for c in codes)


_LINK = re.compile(r"\[((?:\\.|[^\]\\])*)\]\(([^)\s]*)\)")


def plain_text(md_text: str) -> str:
    """The digest's Markdown as plain text for Telegram, which would reject an unescaped ``_`` in legacy Markdown:
    links become "title url", ``**``/``#`` markers go, backslash escapes are undone."""
    text = _LINK.sub(r"\1 \2", md_text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    return re.sub(r"\\(.)", r"\1", text)


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=False,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=False,
    )
    env.filters["md"] = md_escape
    env.filters["url"] = safe_url
    env.filters["ist_date"] = lambda stamp: (
        to_ist_date(stamp).isoformat() if isinstance(stamp, dt.datetime) else str(stamp)
    )
    env.filters["labels"] = _labels
    return env


def render_markdown(data: DigestData) -> str:
    out = _env().get_template("digest.md.j2").render(**as_context(data))
    return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"


def body_html(md_text: str) -> str:
    """The digest's Markdown as an HTML fragment (the text inside was escaped when the Markdown was written)."""
    # No `extra`: it brings attr_list (`{: onclick=... }`), tables and fenced code. Only core Markdown and lists.
    return str(markdown.markdown(md_text, extensions=["sane_lists"]))


def render_html(md_text: str, date_ist: str) -> str:
    body = body_html(md_text)
    return _env().get_template("digest.html.j2").render(body=body, date_ist=date_ist)


def render(data: DigestData) -> tuple[str, str]:
    md_text = render_markdown(data)
    return md_text, render_html(md_text, data.date_ist.isoformat())


def split_for_telegram(md_text: str, limit: int = 4000) -> list[str]:
    """§8.1: Markdown split at 4,000 characters, on line boundaries where possible."""
    parts: list[str] = []
    current = ""
    for line in md_text.splitlines(keepends=True):
        while len(line) > limit:  # a single enormous line
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            parts.append(current)
            current = ""
        current += line
    if current.strip():
        parts.append(current)
    return parts

