"""`sources probe` inspection logic, offline (§12 Phase 0, §13.4-9)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from regthreads.config_loader import SourceConfig
from regthreads.fetch.http import PoliteClient
from regthreads.fetch.probe import (
    UNRESOLVABLE_BY_THIS_COMMAND,
    discover_feeds,
    probe_source,
    render_notes_block,
    render_summary,
    save_fixture,
)

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>RBI Notifications</title>
<item><title>Circular one</title><link>https://rbi.invalid/1</link>
<pubDate>Mon, 15 Sep 2026 10:00:00 +0530</pubDate></item>
<item><title>Circular two</title><link>https://rbi.invalid/2</link>
<pubDate>Fri, 12 Sep 2026 10:00:00 +0530</pubDate></item>
</channel></rss>"""

HTML_LIST = b"""<html><head>
<link rel="alternate" type="application/rss+xml" href="/feed.xml">
</head><body>
<a href="/PDF/npci/upi/circular/2026/OC-200.pdf">OC 200</a>
<a href="/PDF/npci/upi/circular/2026/OC-201.pdf">OC 201</a>
<a href="/about">About</a>
</body></html>"""

EMPTY_HTML = b"<html><body><p>nothing here</p></body></html>"


def source(**over: object) -> SourceConfig:
    base: dict[str, object] = {
        "key": "rbi_notifications",
        "name": "RBI",
        "source_type": "regulator",
        "issuer": "RBI",
        "fetch_kind": "rss",
        "url": "https://rbi.invalid/notifications_rss.xml",
        "cadence_minutes": 30,
        "expected_max_gap_hours": 72,
    }
    return SourceConfig(**{**base, **over})  # type: ignore[arg-type]


def client_for(handler: Callable[[httpx.Request], httpx.Response]) -> PoliteClient:
    return PoliteClient(
        contact_email="ops@regthreads.test",
        transport=httpx.MockTransport(handler),
        obey_robots=False,
        sleep=lambda s: None,
    )


def serve(body: bytes, content_type: str, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda r: httpx.Response(status, content=body, headers={"content-type": content_type})


# =========================================================================== feeds
def test_a_feed_is_counted_and_passes(tmp_path: Path) -> None:
    result = probe_source(client_for(serve(RSS, "application/rss+xml")), source(), tmp_path)
    assert result.verdict == "PASS"
    assert result.item_count == 2
    assert result.newest_item is not None
    assert "2026" in result.newest_item
    assert result.verify_row == "V1"


def test_a_feed_with_no_entries_fails(tmp_path: Path) -> None:
    empty = b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title></channel></rss>'
    result = probe_source(client_for(serve(empty, "application/rss+xml")), source(), tmp_path)
    assert result.verdict == "FAIL"
    assert "no entries" in result.note


def test_an_http_error_is_reported_not_raised(tmp_path: Path) -> None:
    """One dead source must not stop a `--all` run (§NFR-5)."""
    result = probe_source(client_for(serve(b"", "text/html", status=404)), source(), tmp_path)
    assert result.verdict == "FAIL"
    assert "404" in result.note


def test_a_probe_failure_does_not_degrade_the_source(tmp_path: Path) -> None:
    """The probe reports; it does not trip a breaker that would then skip the source for 6 hours."""
    client = client_for(serve(b"", "text/html", status=500))
    for _ in range(6):
        probe_source(client, source(), tmp_path)
    assert client._breakers == {}


# =========================================================================== html listings
def test_selector_hits_are_counted(tmp_path: Path) -> None:
    src = source(
        key="npci_upi",
        fetch_kind="html_list",
        issuer="NPCI",
        url="https://npci.invalid/upi/circular",
        config={"item_selector": "a[href*='/PDF/npci/upi/circular/']"},
    )
    result = probe_source(client_for(serve(HTML_LIST, "text/html")), src, tmp_path)
    assert result.verdict == "PASS"
    assert result.selector_hits == 2
    assert result.item_count == 3  # every anchor on the page
    assert result.verify_row == "V7"


def test_a_selector_matching_nothing_fails_even_on_http_200(tmp_path: Path) -> None:
    """A drifted selector is the failure mode the VERIFY marker on these pages exists for."""
    src = source(
        key="npci_upi",
        fetch_kind="html_list",
        url="https://npci.invalid/upi/circular",
        config={"item_selector": "a[href*='/PDF/npci/upi/circular/']"},
    )
    result = probe_source(client_for(serve(EMPTY_HTML, "text/html")), src, tmp_path)
    assert result.verdict == "FAIL"
    assert result.status == 200
    assert "selector matched nothing" in result.note


def test_an_html_list_without_a_configured_selector_passes_on_anchors(tmp_path: Path) -> None:
    src = source(key="rbi_drafts", fetch_kind="html_list", url="https://rbi.invalid/drafts")
    result = probe_source(client_for(serve(HTML_LIST, "text/html")), src, tmp_path)
    assert result.verdict == "PASS"
    assert result.selector_hits is None


# =========================================================================== json
def test_a_json_api_reports_its_row_count(tmp_path: Path) -> None:
    body = b'{"Table": [{"NEWSID": "1"}, {"NEWSID": "2"}], "Table1": []}'
    src = source(key="bse_announcements", fetch_kind="json_api", url="https://bse.invalid/api")
    result = probe_source(client_for(serve(body, "application/json")), src, tmp_path)
    assert result.verdict == "PASS"
    assert result.item_count == 2
    assert "Table" in result.note


def test_a_non_json_response_from_a_json_api_fails(tmp_path: Path) -> None:
    src = source(key="bse_announcements", fetch_kind="json_api", url="https://bse.invalid/api")
    result = probe_source(client_for(serve(b"<html>blocked</html>", "text/html")), src, tmp_path)
    assert result.verdict == "FAIL"
    assert "not JSON" in result.note


# =========================================================================== placeholders
def test_a_placeholder_url_is_skipped_without_a_request(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"x")

    src = source(key="editorial_et", url="REPLACE_WITH_FEED_FROM_ET_RSS_INDEX")
    result = probe_source(client_for(handler), src, tmp_path)
    assert result.verdict == "SKIP"
    assert calls == []


# =========================================================================== fixtures (§13.5, F18)
def test_a_fixture_is_saved_under_the_source_key(tmp_path: Path) -> None:
    probe_source(client_for(serve(RSS, "application/rss+xml")), source(), tmp_path)
    saved = tmp_path / "rbi_notifications" / "listing.xml"
    assert saved.is_file()
    assert saved.read_bytes() == RSS


@pytest.mark.parametrize(
    ("content_type", "body", "expected"),
    [
        ("application/rss+xml", b"<rss/>", "listing.xml"),
        ("text/html", b"<html></html>", "listing.html"),
        ("application/json", b"{}", "listing.json"),
        ("application/pdf", b"%PDF-1.4", "listing.pdf"),
    ],
)
def test_the_fixture_extension_follows_the_content_type(
    tmp_path: Path, content_type: str, body: bytes, expected: str
) -> None:
    assert save_fixture(tmp_path, "k", body, content_type).name == expected


def test_the_extension_falls_back_to_sniffing_the_body(tmp_path: Path) -> None:
    """Real regulator servers send `text/plain` and `application/octet-stream` for XML."""
    assert save_fixture(tmp_path, "k", b'<?xml version="1.0"?><rss/>', "text/plain").name == "listing.xml"
    assert save_fixture(tmp_path, "k", b"%PDF-1.7", None).name == "listing.pdf"


# =========================================================================== autodiscovery
def test_feed_autodiscovery_finds_and_absolutises_the_link() -> None:
    found = discover_feeds(HTML_LIST, "https://npci.invalid/upi/circular")
    assert found == ["https://npci.invalid/feed.xml"]


def test_autodiscovery_ignores_non_feed_alternates() -> None:
    body = b'<html><head><link rel="alternate" type="text/html" href="/print"></head></html>'
    assert discover_feeds(body, "https://x.invalid/") == []


def test_autodiscovery_handles_a_multi_valued_rel() -> None:
    body = b'<html><head><link rel="alternate home" type="application/atom+xml" href="/a.xml"></head></html>'
    assert discover_feeds(body, "https://x.invalid/") == ["https://x.invalid/a.xml"]


# =========================================================================== reporting (F15)
def test_the_summary_lists_the_rows_this_command_cannot_resolve(tmp_path: Path) -> None:
    results = [probe_source(client_for(serve(RSS, "application/rss+xml")), source(), tmp_path)]
    summary = render_summary(results)
    assert "1 pass, 0 fail, 0 skipped" in summary
    for row in UNRESOLVABLE_BY_THIS_COMMAND:
        assert row in summary


def test_the_summary_reports_discovered_feeds(tmp_path: Path) -> None:
    src = source(key="rbi_drafts", fetch_kind="html_list", url="https://rbi.invalid/drafts")
    results = [probe_source(client_for(serve(HTML_LIST, "text/html")), src, tmp_path)]
    assert "https://rbi.invalid/feed.xml" in render_summary(results)


def test_the_notes_block_is_a_dated_markdown_table(tmp_path: Path) -> None:
    results = [probe_source(client_for(serve(RSS, "application/rss+xml")), source(), tmp_path)]
    block = render_notes_block(results, "2026-09-19 22:00 IST")
    assert "## `sources probe` — 2026-09-19 22:00 IST" in block
    assert "| `rbi_notifications` | V1 | **PASS** |" in block
    assert block.lstrip().startswith("---")


def test_every_probeable_source_key_maps_to_a_verify_row(repo_root: Path) -> None:
    """A new source with no Appendix A row would silently report against nothing."""
    from regthreads.config_loader import load_config
    from regthreads.fetch.probe import SOURCE_VERIFY_ROWS

    for src in load_config(repo_root / "config").sources:
        assert src.key in SOURCE_VERIFY_ROWS, f"{src.key} has no Appendix A row in SOURCE_VERIFY_ROWS"


# =========================================================================== one bad source must not stop --all
def test_a_malformed_css_selector_yields_a_fail_row_not_a_raise(tmp_path: Path) -> None:
    """D-047: a `--all` run survives a broken source. Catching only FetchError did not deliver that —
    a bad selector in YAML raises SelectorSyntaxError out of soup.select() and killed the whole run."""
    src = source(
        key="npci_upi",
        fetch_kind="html_list",
        url="https://npci.invalid/upi",
        config={"item_selector": "a[href*='unclosed"},
    )
    result = probe_source(client_for(serve(HTML_LIST, "text/html")), src, tmp_path)
    assert result.verdict == "FAIL"
    assert "SelectorSyntaxError" in result.note


def test_an_unwritable_fixture_directory_does_not_stop_the_probe(tmp_path: Path) -> None:
    blocked = tmp_path / "ro"
    blocked.mkdir()
    blocked.chmod(0o500)
    try:
        result = probe_source(client_for(serve(RSS, "application/rss+xml")), source(), blocked)
        assert result.verdict == "PASS"  # the feed was still inspected
        assert "could not save fixture" in result.note
    finally:
        blocked.chmod(0o700)


def test_a_malformed_url_in_config_yields_a_fail_row(tmp_path: Path) -> None:
    """A protocol-relative or broken URL is an InvalidRequestURL, which the probe must report."""
    client = client_for(serve(RSS, "application/rss+xml"))
    result = probe_source(client, source(url="//rbi.invalid/f.xml"), tmp_path)
    assert result.verdict == "FAIL"
    assert "InvalidRequestURL" in result.note


def test_html_masquerading_as_a_feed_is_not_counted_as_entries(tmp_path: Path) -> None:
    """A 200 carrying an error page must not look like a healthy feed."""
    result = probe_source(
        client_for(serve(b"<html><body><h1>503 Service Unavailable</h1></body></html>", "text/html")),
        source(),
        tmp_path,
    )
    assert result.verdict == "FAIL"
    assert result.item_count == 0
