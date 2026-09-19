"""`regthreads sources probe` — resolve the Appendix A VERIFY rows against the live sources (§12 Phase 0).

What the probe does per source: one polite GET of the configured URL, then report the HTTP status, the
content type, how many items the response actually contains, and save the raw bytes as a fixture under
`tests/fixtures/<source_key>/` so every later adapter test runs offline (§13.4-9, §13.5).

What it does **not** do: decide anything. It reports PASS / FAIL / SKIP / UNKNOWN and writes nothing to
`docs/source-notes.md` unless asked with `--write-notes` (finding F13). Six Appendix A rows cannot be
resolved by this command at all — they need a human or a different command — and the probe says so
explicitly rather than leaving them silently unaddressed (finding F15).

Fixtures go in one directory per **source key**, not per issuer: §12, §4.3's legend and `CLAUDE.md` all
agree on that, against §9's tree (finding F18).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import feedparser
from bs4 import BeautifulSoup

from regthreads.config_loader import SourceConfig
from regthreads.fetch.http import PoliteClient
from regthreads.logging import get_logger

log = get_logger(__name__)

Verdict = Literal["PASS", "FAIL", "SKIP", "UNKNOWN"]

#: Appendix A rows this command cannot decide. Printed so a run never looks more complete than it is.
UNRESOLVABLE_BY_THIS_COMMAND: dict[str, str] = {
    "V8": "BSE Terms of Use — a legal reading by the owner; only the endpoint half is probeable, and the "
    "source ships disabled until that decision is made (A-4)",
    "V9": "Watchlist scrip codes — read off each company page on bseindia.com",
    "V12": "LiteLLM capabilities and Vertex model ids — `regthreads llm probe`",
    "V13": "fastembed model name and dimension — `fastembed.TextEmbedding.list_supported_models()`",
    "V14": "pgvector image tag — Docker Hub (resolved 2026-09-19: 0.8.6-pg16-bookworm)",
    "V15": "RBI holiday list — the RBI 'Bank Holidays' page, needed in Phase 5",
    "V16": "Vertex Model Garden enablement, region and quota — the GCP console plus `regthreads llm probe`",
}

#: Which Appendix A row each source key speaks to, for the printed summary.
SOURCE_VERIFY_ROWS: dict[str, str] = {
    "rbi_notifications": "V1",
    "rbi_press_releases": "V2",
    "rbi_circular_index": "V3",
    "rbi_drafts": "V4",
    "sebi_rss": "V6",
    "npci_upi": "V7",
    "npci_rupay": "V7",
    "npci_imps": "V7",
    "npci_nach": "V7",
    "npci_aeps": "V7",
    "npci_bbps": "V7",
    "npci_netc": "V7",
    "bse_announcements": "V8",
    "editorial_entrackr": "V10",
    "editorial_medianama": "V10",
    "editorial_finshots": "V10",
    "editorial_moneycontrol": "V10",
    "editorial_et": "V10",
    "reddit_indiainvestments": "V11",
    "reddit_fintech": "V11",
    "reddit_developersindia": "V11",
}

_EXTENSION_BY_MIME = {
    "application/rss+xml": "xml",
    "application/atom+xml": "xml",
    "application/xml": "xml",
    "text/xml": "xml",
    "application/json": "json",
    "text/html": "html",
    "application/pdf": "pdf",
}


@dataclass
class ProbeResult:
    """One source, one GET, everything observed. Nothing here is interpreted or acted on."""

    source_key: str
    url: str
    verdict: Verdict
    verify_row: str | None = None
    status: int | None = None
    content_type: str | None = None
    bytes_len: int | None = None
    item_count: int | None = None
    newest_item: str | None = None
    fixture_path: str | None = None
    discovered_feeds: list[str] = field(default_factory=list)
    selector_hits: int | None = None
    note: str = ""
    elapsed_ms: int | None = None

    def as_row(self) -> str:
        bits = [f"{self.verdict:<7}", f"{self.source_key:<24}"]
        bits.append(f"{self.verify_row or '--':<4}")
        bits.append(f"{self.status or '---':>4}")
        bits.append(f"{(self.content_type or '-'):<26}")
        bits.append(f"items={self.item_count if self.item_count is not None else '-':<5}")
        if self.selector_hits is not None:
            bits.append(f"sel={self.selector_hits:<4}")
        if self.note:
            bits.append(self.note)
        return "  ".join(bits)


def _extension_for(content_type: str | None, body: bytes) -> str:
    if content_type:
        base = content_type.split(";")[0].strip().lower()
        if base in _EXTENSION_BY_MIME:
            return _EXTENSION_BY_MIME[base]
    head = body[:400].lstrip()
    if head.startswith(b"<?xml") or head.startswith(b"<rss") or head.startswith(b"<feed"):
        return "xml"
    if head.startswith(b"{") or head.startswith(b"["):
        return "json"
    if head.startswith(b"%PDF"):
        return "pdf"
    return "html"


def save_fixture(fixtures_dir: Path, source_key: str, body: bytes, content_type: str | None) -> Path:
    """Write the raw bytes to `tests/fixtures/<source_key>/listing.<ext>` (§13.5, finding F18)."""
    target_dir = fixtures_dir / source_key
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"listing.{_extension_for(content_type, body)}"
    path.write_bytes(body)
    return path


def _attr(tag: object, name: str) -> str:
    """One attribute as a string. BeautifulSoup returns a list for multi-valued attributes like `rel`."""
    value = tag.get(name) if hasattr(tag, "get") else None
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value)
    return str(value)


def discover_feeds(body: bytes, base_url: str) -> list[str]:
    """RSS autodiscovery: `<link rel="alternate" type="application/rss+xml">` (§12 Phase 0, §4.3)."""
    from urllib.parse import urljoin

    soup = BeautifulSoup(body, "lxml")
    found: list[str] = []
    for link in soup.find_all("link"):
        if "alternate" not in _attr(link, "rel").lower():
            continue
        kind = _attr(link, "type").lower()
        href = _attr(link, "href")
        if href and any(token in kind for token in ("rss", "atom", "xml")):
            found.append(urljoin(base_url, href))
    return found


def _inspect_feed(body: bytes) -> tuple[int, str | None]:
    parsed = feedparser.parse(body)
    entries = parsed.get("entries", [])
    newest = None
    for entry in entries:
        stamp = entry.get("published") or entry.get("updated")
        if stamp:
            newest = str(stamp)
            break
    return len(entries), newest


def _inspect_html(body: bytes, source: SourceConfig, base_url: str) -> tuple[int, int | None, list[str]]:
    """Return (anchor count, configured-selector hits, discovered feeds)."""
    soup = BeautifulSoup(body, "lxml")
    anchors = len(soup.find_all("a"))
    selector = source.config.get("item_selector") or source.config.get("table_selector")
    hits = len(soup.select(selector)) if isinstance(selector, str) else None
    return anchors, hits, discover_feeds(body, base_url)


def _inspect_json(body: bytes) -> tuple[int, str]:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        return 0, f"response is not JSON: {exc}"
    if isinstance(payload, list):
        return len(payload), "top level is a list"
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, list):
                return len(value), f"rows under {key!r}; keys={sorted(payload)[:6]}"
        return 0, f"no list field; keys={sorted(payload)[:6]}"
    return 0, "unexpected JSON shape"


def probe_source(client: PoliteClient, source: SourceConfig, fixtures_dir: Path) -> ProbeResult:
    """Fetch one source's URL and report what came back. Never raises on a source-level failure."""
    row = SOURCE_VERIFY_ROWS.get(source.key)
    result = ProbeResult(source_key=source.key, url=source.url, verdict="FAIL", verify_row=row)

    if "REPLACE_WITH" in source.url:
        result.verdict = "SKIP"
        result.note = "URL is still a placeholder in config/sources.yaml"
        return result

    try:
        # source_key is intentionally omitted: a probe reports a failure, it does not degrade a source.
        response = client.get(source.url)
    except Exception as exc:
        # Deliberately broad. The contract is that one bad source produces a FAIL row and the `--all`
        # run continues (D-047), and a FetchError is not the only way a source can misbehave: an
        # invalid CSS selector in YAML, a decoding failure, an unwritable fixture directory. Narrowing
        # this to FetchError is what let a single malformed selector abort an entire run.
        result.note = f"{type(exc).__name__}: {exc}"
        log.warning("probe.failed", source_key=source.key, error=str(exc))
        return result

    result.status = response.status_code
    result.content_type = response.mime
    result.bytes_len = len(response.content)
    result.elapsed_ms = response.elapsed_ms
    if response.final_url != source.url:
        result.note = f"redirected to {response.final_url}"

    try:
        result.fixture_path = str(save_fixture(fixtures_dir, source.key, response.content, response.mime))
    except OSError as exc:
        result.note = (result.note + " " if result.note else "") + f"could not save fixture: {exc}"

    try:
        _inspect(result, source, response)
    except Exception as exc:
        result.verdict = "FAIL"
        result.note = (result.note + " " if result.note else "") + f"{type(exc).__name__}: {exc}"
        log.warning("probe.inspect_failed", source_key=source.key, error=str(exc))
        return result

    log.info(
        "probe.done",
        source_key=source.key,
        verdict=result.verdict,
        status=result.status,
        items=result.item_count,
    )
    return result


def _inspect(result: ProbeResult, source: SourceConfig, response: object) -> None:
    """Interpret the body. Raises on a malformed selector or unparseable content; the caller records it."""
    content: bytes = response.content  # type: ignore[attr-defined]
    final_url: str = response.final_url  # type: ignore[attr-defined]
    if source.fetch_kind == "rss":
        count, newest = _inspect_feed(content)
        result.item_count, result.newest_item = count, newest
        result.verdict = "PASS" if count > 0 else "FAIL"
        if count == 0:
            result.note = (result.note + " " if result.note else "") + "feed parsed but has no entries"
    elif source.fetch_kind == "html_list":
        anchors, hits, feeds = _inspect_html(content, source, final_url)
        result.item_count, result.selector_hits, result.discovered_feeds = anchors, hits, feeds
        # A 200 with zero configured-selector hits is the signal that a selector has drifted, which is
        # exactly what the VERIFY marker on these pages is about — so it is a FAIL, not a PASS.
        result.verdict = "PASS" if (hits is None and anchors > 0) or (hits or 0) > 0 else "FAIL"
        if hits == 0:
            result.note = (result.note + " " if result.note else "") + "configured selector matched nothing"
    else:
        count, note = _inspect_json(content)
        result.item_count = count
        result.verdict = "PASS" if count > 0 else "FAIL"
        result.note = (result.note + " " if result.note else "") + note


def render_summary(results: list[ProbeResult]) -> str:
    """A human-readable report, including the rows this command cannot decide (finding F15)."""
    lines = [
        f"{'VERDICT':<7}  {'SOURCE':<24}  {'ROW':<4}  {'HTTP':>4}  {'CONTENT-TYPE':<26}  ITEMS",
        "-" * 100,
    ]
    lines += [r.as_row() for r in results]

    counts = {v: sum(1 for r in results if r.verdict == v) for v in ("PASS", "FAIL", "SKIP")}
    lines.append("")
    lines.append(f"{counts['PASS']} pass, {counts['FAIL']} fail, {counts['SKIP']} skipped")

    feeds = [(r.source_key, f) for r in results for f in r.discovered_feeds]
    if feeds:
        lines.append("")
        lines.append("Feeds discovered by autodiscovery:")
        lines += [f"  {key}: {url}" for key, url in feeds]

    lines.append("")
    lines.append("UNKNOWN — Appendix A rows this command cannot resolve:")
    lines += [f"  {row}: {why}" for row, why in sorted(UNRESOLVABLE_BY_THIS_COMMAND.items())]
    return "\n".join(lines)


def render_notes_block(results: list[ProbeResult], when: str) -> str:
    """A dated block for `docs/source-notes.md`, appended only under `--write-notes` (finding F13)."""
    lines = [f"\n---\n\n## `sources probe` — {when}\n"]
    lines.append("| Source | Row | Verdict | HTTP | Content-type | Items | Selector hits | Note |")
    lines.append("|---|---|---|---:|---|---:|---:|---|")
    for r in results:
        lines.append(
            f"| `{r.source_key}` | {r.verify_row or ''} | **{r.verdict}** | {r.status or ''} | "
            f"{r.content_type or ''} | {r.item_count if r.item_count is not None else ''} | "
            f"{r.selector_hits if r.selector_hits is not None else ''} | {r.note} |"
        )
    unresolved = ", ".join(sorted(UNRESOLVABLE_BY_THIS_COMMAND))
    lines.append(f"\nNot resolvable by this command: {unresolved} — see the register above.\n")
    return "\n".join(lines)
