"""Feed parsing (§4.3) against the saved live responses, and the IST helpers (§13.4-10, F053)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from regthreads import ist
from regthreads.fetch import rss

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_rbi_feed_entries_carry_the_whole_document_in_the_description() -> None:
    entries = rss.parse_feed((FIXTURES / "rbi_notifications" / "listing.xml").read_bytes())
    assert len(entries) == 10
    first = entries[0]
    assert first.link == "https://www.rbi.org.in/scripts/NotificationUser.aspx?Id=13712&Mode=0"
    assert "RBI/2026-2027/269" in first.body_html
    assert "&#8377;" not in first.title and "₹" in first.title  # CDATA entities are decoded in titles


def test_zoneless_rbi_dates_are_read_as_ist_not_utc() -> None:
    """feedparser would have put this at 16:55 UTC, 5.5 hours into the future of the real time."""
    stamp = rss.parse_feed_date("Wed, 23 Sep 2026 16:55:00")
    assert stamp == dt.datetime(2026, 9, 23, 16, 55, tzinfo=IST)
    assert stamp is not None and stamp.astimezone(dt.UTC).hour == 11


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("23 Sep, 2026 +0530", dt.datetime(2026, 9, 23, tzinfo=IST)),  # SEBI's non-RFC-822 form
        ("Wed, 23 Sep 2026 16:55:00 +0000", dt.datetime(2026, 9, 23, 16, 55, tzinfo=dt.UTC)),
        ("2026-09-23T10:00:00Z", dt.datetime(2026, 9, 23, 10, tzinfo=dt.UTC)),
        ("2026-09-23T10:00:00", dt.datetime(2026, 9, 23, 10, tzinfo=IST)),
        ("5 Oct 2026", dt.datetime(2026, 10, 5, tzinfo=IST)),
    ],
)
def test_feed_date_forms(raw: str, expected: dt.datetime) -> None:
    assert rss.parse_feed_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "yesterday-ish"])
def test_unreadable_dates_are_none(raw: str | None) -> None:
    assert rss.parse_feed_date(raw) is None


def test_sebi_feed_skips_nothing_and_has_the_channel_link_first() -> None:
    entries = rss.parse_feed((FIXTURES / "sebi_rss" / "listing.xml").read_bytes())
    assert len(entries) == 30
    assert all(e.link.startswith("https://www.sebi.gov.in/") for e in entries)


def test_atom_entries_are_read_too() -> None:
    atom = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Hello &amp; bye</title>
    <link href="https://example.invalid/a"/><id>tag:1</id><updated>2026-09-23T10:00:00Z</updated>
    <summary>s</summary></entry></feed>"""
    (entry,) = rss.parse_feed(atom)
    assert (entry.title, entry.link, entry.guid, entry.published) == (
        "Hello & bye",
        "https://example.invalid/a",
        "tag:1",
        "2026-09-23T10:00:00Z",
    )


def test_garbage_and_hostile_xml_do_not_raise() -> None:
    assert rss.parse_feed(b"") == []
    assert rss.parse_feed(b"not xml at all") == []
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    assert len(rss.parse_feed(bomb)) == 1  # entities are not expanded; the parse still completes


# --------------------------------------------------------------------------- ist.py
def test_an_ist_day_is_a_half_open_utc_interval() -> None:
    start, end = ist.ist_day_bounds(dt.date(2026, 9, 23))
    assert start == dt.datetime(2026, 9, 22, 18, 30, tzinfo=dt.UTC)
    assert end == dt.datetime(2026, 9, 23, 18, 30, tzinfo=dt.UTC)


def test_to_ist_date_around_midnight() -> None:
    """23:45 IST on the 23rd is 18:15 UTC the 23rd; 00:30 IST on the 24th is 19:00 UTC the 23rd."""
    assert ist.to_ist_date(dt.datetime(2026, 9, 23, 18, 15, tzinfo=dt.UTC)) == dt.date(2026, 9, 23)
    assert ist.to_ist_date(dt.datetime(2026, 9, 23, 19, 0, tzinfo=dt.UTC)) == dt.date(2026, 9, 24)
    assert ist.to_ist_date(dt.datetime(2026, 9, 23, 19, 0)) == dt.date(2026, 9, 24)  # naive means UTC


def test_both_sides_of_the_boundary_fall_in_the_right_interval() -> None:
    late = dt.datetime(2026, 9, 23, 23, 45, tzinfo=ist.IST).astimezone(dt.UTC)
    early = dt.datetime(2026, 9, 24, 0, 30, tzinfo=ist.IST).astimezone(dt.UTC)
    start, end = ist.ist_day_bounds(dt.date(2026, 9, 23))
    assert start <= late < end
    assert not (start <= early < end)


def test_localize_ist_only_touches_naive_values() -> None:
    naive = dt.datetime(2026, 1, 1, 12)
    assert ist.localize_ist(naive).utcoffset() == dt.timedelta(hours=5, minutes=30)
    aware = dt.datetime(2026, 1, 1, 12, tzinfo=dt.UTC)
    assert ist.localize_ist(aware) is aware
