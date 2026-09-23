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
def test_the_npci_pages_are_still_javascript_shells(key: str) -> None:
    """Documents the state that made the §4.4 selectors unusable, so a change is noticed.

    If NPCI ever serves the circular list in the initial HTML again, this test fails — which is the
    signal to reinstate a selector-based adapter instead of whatever replaces it.
    """
    body = fixture(key, "listing.html")
    assert len(re.findall(rb"<a\b", body)) == 0, f"{key} now has anchors in the server HTML"
    assert b".pdf" not in body.lower(), f"{key} now carries PDF links in the server HTML"
