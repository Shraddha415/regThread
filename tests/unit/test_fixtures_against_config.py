"""The committed fixtures must stay consistent with `config/*.yaml`.

These are the saved responses from a real `sources probe` run, so they are the closest thing to a
regression test against the live sources that can run offline (§13.4-9). They catch the failure mode
that matters most: a source quietly starts emitting something the configuration does not handle, and
nothing notices because the fetch still returns 200.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

import feedparser
import pytest

from regthreads.config_loader import load_config

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def source_config(repo_root: Path, key: str) -> object:
    return next(s for s in load_config(repo_root / "config").sources if s.key == key)


def fixture(key: str, name: str) -> bytes:
    path = FIXTURES / key / name
    if not path.is_file():
        pytest.skip(f"{path} not present; run `regthreads sources probe {key}`")
    return path.read_bytes()


# =========================================================================== SEBI (V6)
def sebi_entries() -> list[object]:
    parsed = feedparser.parse(fixture("sebi_rss", "listing.xml"))
    assert not parsed.bozo, "the saved SEBI feed no longer parses"
    return list(parsed.entries)


def test_the_sebi_feed_fixture_has_items() -> None:
    assert len(sebi_entries()) >= 10


def test_every_sebi_path_in_the_fixture_has_a_doc_kind(repo_root: Path) -> None:
    """§4.4 classifies SEBI items by URL path. An unmapped path means `doc_kind` is silently NULL.

    The live feed on 2026-09-24 carried `/enforcement/recovery-proceedings/` for 12 of 30 items, which
    §4.4 did not map at all — found by exactly this comparison.
    """
    mapping = source_config(repo_root, "sebi_rss").config["doc_kind_by_path"]  # type: ignore[attr-defined]
    unmapped: set[str] = set()
    for entry in sebi_entries():
        path = urlparse(entry.link).path
        if not any(prefix in path for prefix in mapping):
            unmapped.add("/".join(path.split("/")[:3]) + "/")
    assert not unmapped, f"SEBI paths with no doc_kind mapping: {sorted(unmapped)}"


def test_sebi_doc_kinds_are_all_valid_enum_values(repo_root: Path) -> None:
    from regthreads.db.models import DocKind

    mapping = source_config(repo_root, "sebi_rss").config["doc_kind_by_path"]  # type: ignore[attr-defined]
    valid = {k.value for k in DocKind}
    assert set(mapping.values()) <= valid, f"unknown doc_kind: {set(mapping.values()) - valid}"


# =========================================================================== editorial feeds (V10)
@pytest.mark.parametrize("key", ["editorial_medianama", "editorial_finshots"])
def test_editorial_feed_fixtures_parse_and_have_entries(key: str) -> None:
    parsed = feedparser.parse(fixture(key, "listing.xml"))
    assert not parsed.bozo, f"{key} fixture no longer parses"
    assert len(parsed.entries) >= 5
    assert parsed.entries[0].get("link", "").startswith("http")


# =========================================================================== NPCI (V7)
@pytest.mark.parametrize("key", ["npci_upi", "npci_rupay", "npci_imps", "npci_nach", "npci_aeps"])
def test_the_npci_fixtures_are_spa_shells(key: str) -> None:
    """These fixtures are from the **retired** `/what-we-do/<product>/circular(s)` paths.

    They are kept because they document why §4.4's selectors could never work: NPCI's SPA catch-all
    answers every unknown path with the same ~7 KB shell, which is what made the first probe report a
    misleading 200. The real URLs — `/circulars/<product>`, from NPCI's own sitemap — return 403, so no
    fixture exists for them.
    """
    body = fixture(key, "listing.html")
    assert len(re.findall(rb"<a\b", body)) == 0, f"{key} now has anchors in the server HTML"
    assert b".pdf" not in body.lower(), f"{key} now carries PDF links in the server HTML"


# =========================================================================== RBI (V1-V4)
def test_the_rbi_feeds_parse_and_carry_items() -> None:
    for key in ("rbi_notifications", "rbi_press_releases"):
        parsed = feedparser.parse(fixture(key, "listing.xml"))
        assert not parsed.bozo, f"{key} fixture no longer parses"
        assert len(parsed.entries) >= 5


def test_rbi_pubdate_has_no_timezone_offset() -> None:
    """§13.4-10 trap, pinned as a test.

    RBI writes `Wed, 23 Sep 2026 16:55:00` with **no** offset. A standard RFC-822 parser reads that as
    UTC and shifts every item 5h30m earlier, which would silently misdate every circular. The date must
    be parsed as Asia/Kolkata. If RBI ever starts sending an offset, this fails and the special-casing
    can go.
    """
    parsed = feedparser.parse(fixture("rbi_notifications", "listing.xml"))
    published = parsed.entries[0].get("published", "")
    assert published, "no pubDate on the newest item"
    assert not re.search(r"(\+|-)\d{4}$|\b(GMT|UTC|IST)$", published.strip()), (
        f"RBI now sends a timezone offset ({published!r}); the Asia/Kolkata assumption can be revisited"
    )


def test_rbi_notification_items_have_no_guid() -> None:
    """Identity has to come from the `Id=` query parameter, not from a feed guid (§5.0)."""
    parsed = feedparser.parse(fixture("rbi_notifications", "listing.xml"))
    entry = parsed.entries[0]
    assert "Id=" in entry.link, f"unexpected link shape: {entry.link}"
    assert entry.get("id", entry.link) == entry.link, "RBI now provides a distinct guid"


def test_the_rbi_circular_index_matches_the_configured_selectors(repo_root: Path) -> None:
    """§4.3's documented columns and §4.4's selectors, checked against the real page."""
    from bs4 import BeautifulSoup

    config = source_config(repo_root, "rbi_circular_index").config  # type: ignore[attr-defined]
    soup = BeautifulSoup(fixture("rbi_circular_index", "listing.html"), "lxml")

    table = soup.select_one(config["table_selector"])
    assert table is not None, f"{config['table_selector']} matched nothing"
    headers = [th.get_text(strip=True) for th in table.select("th")]
    assert headers == ["Circular Number", "Date Of Issue", "Department", "Subject", "Meant For"]

    links = table.select(config["row_link_selector"])
    assert len(links) >= 10, f"only {len(links)} row links"
    assert links[0].get("href", "").startswith("BS_CircularIndexDisplay.aspx?Id="), (
        "row hrefs are relative and Id-keyed; a change here breaks identity"
    )


def test_meant_for_is_often_empty_in_the_real_index() -> None:
    """§5.3 gives this column confidence 0.9. It is blank more often than not, so 'empty' must mean
    unknown rather than 'applies to everyone'."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(fixture("rbi_circular_index", "listing.html"), "lxml")
    table = soup.select_one("table.tablebg")
    assert table is not None
    cells = [tr.select("td") for tr in table.select("tr")]
    meant_for = [c[4].get_text(strip=True) for c in cells if len(c) >= 5]
    assert meant_for, "no data rows found"
    blank = sum(1 for v in meant_for if not v or v in {"\xa0", "&nbsp;"})
    assert blank > 0, "Meant For is now always populated; the empty-means-unknown rule can be revisited"
