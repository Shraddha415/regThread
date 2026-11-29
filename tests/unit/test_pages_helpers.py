"""The pure logic behind the UI pages (§7): who a document addresses, date phrasing, the calendar."""

from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from regthreads.api import pages


def _vocab() -> dict[str, SimpleNamespace]:
    rows = [
        ("RE_ALL", "RBI", None),
        ("SCB", "RBI", None),
        ("PAYMENTS_BANK", "RBI", "SCB"),
        ("PSO", "RBI", None),
        ("PA", "RBI", "PSO"),
        ("TPAP", "NPCI", None),
    ]
    return {code: SimpleNamespace(code=code, regulator=reg, parent_code=parent) for code, reg, parent in rows}


def test_covering_codes_walks_parents_and_adds_re_all_for_rbi_entities() -> None:
    vocab = _vocab()
    assert pages.covering_codes("PAYMENTS_BANK", vocab) == ("PAYMENTS_BANK", "SCB", "RE_ALL")  # type: ignore[arg-type]
    assert pages.covering_codes("TPAP", vocab) == ("TPAP",)  # type: ignore[arg-type]
    assert pages.covering_codes("NOT_A_CODE", vocab) == ()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("applies_to", "exclusions", "expected"),
    [
        (["PA"], [], True),
        (["PSO"], [], True),  # §4.7: a parent code addresses its children
        (["RE_ALL"], [], True),
        (["PSO"], ["PA"], False),  # ...unless a parenthetical carves them out
        (["SCB"], [], False),
        ([], [], None),  # addressee block not extracted: unknown, never "does not apply"
    ],
)
def test_addressed_to(applies_to: list[str], exclusions: list[str], expected: bool | None) -> None:
    profile = (("PA", pages.covering_codes("PA", _vocab())),)  # type: ignore[arg-type]
    assert pages.addressed_to(applies_to, exclusions, profile) is expected


def test_addressed_to_is_unknown_without_a_profile() -> None:
    assert pages.addressed_to(["PA"], [], ()) is None


@pytest.mark.parametrize(
    ("days", "phrase"),
    [(0, "today"), (1, "tomorrow"), (-1, "yesterday"), (12, "in 12 days"), (-3, "3 days ago")],
)
def test_due_phrase(days: int, phrase: str) -> None:
    assert pages.due_phrase(days) == phrase


def test_ago_buckets() -> None:
    now = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)
    assert pages.ago(None, now) == "never"
    assert pages.ago(now - dt.timedelta(seconds=30), now) == "just now"
    assert pages.ago(now - dt.timedelta(minutes=12), now) == "12 min ago"
    assert pages.ago(now - dt.timedelta(hours=5), now) == "5 h ago"
    assert pages.ago(now - dt.timedelta(days=4), now) == "4 days ago"


def test_cursor_round_trips_and_rejects_garbage() -> None:
    event = SimpleNamespace(published_at=dt.datetime(2026, 11, 28, 6, 30, tzinfo=dt.UTC), id=uuid.uuid4())
    assert pages.decode_cursor(pages.encode_cursor(event)) == (event.published_at, event.id)  # type: ignore[arg-type]
    assert pages.decode_cursor(None) is None
    with pytest.raises(HTTPException) as excinfo:
        pages.decode_cursor("not-a-cursor")
    assert excinfo.value.status_code == 400  # §7: a bad cursor is a 400, not a silent first page


def _event(**kw: object) -> SimpleNamespace:
    base = {
        "effective_date": dt.date(2027, 1, 21),
        "effective_date_kind": pages.EffectiveDateKind.EXPLICIT,
        "effective_dates": [],
        "doc_kind": pages.DocKind.CIRCULAR,
        "published_at": dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
    }
    return SimpleNamespace(**{**base, **kw})


def test_a_consultation_deadline_is_never_called_effective() -> None:
    """A draft's date is when comments close. Calling it "effective" would invent an obligation."""
    tz = pages.ZoneInfo("Asia/Kolkata")
    assert pages.effective_phrase(_event(), tz) == "Effective 21 Jan 2027"  # type: ignore[arg-type]
    draft = _event(doc_kind=pages.DocKind.DRAFT)
    assert pages.effective_phrase(draft, tz) == "Comments close 21 Jan 2027"  # type: ignore[arg-type]


def test_phase_note_says_whose_date_the_headline_is_and_what_follows() -> None:
    """§5.2 rule 5: the headline date of a phased document is only the earliest phase."""
    phased = _event(
        effective_date_kind=pages.EffectiveDateKind.PHASED,
        effective_dates=[
            {"date": "2027-03-23", "scope": "Payment aggregators", "is_deadline": False},
            {"date": "2027-01-21", "scope": "Card networks", "is_deadline": False},
            {"date": "not-a-date", "scope": "garbage from OCR"},
        ],
    )
    note = pages.phase_note(phased)  # type: ignore[arg-type]
    assert note is not None
    assert (note["scope"], note["total"]) == ("Card networks", 2)
    assert note["later"] == [(dt.date(2027, 3, 23), "Payment aggregators")]
    assert pages.phase_note(_event()) is None  # type: ignore[arg-type]


def test_horizon_pos_is_monotonic_and_stays_on_the_track() -> None:
    """Near dates get more room, but a later date is never drawn left of an earlier one."""
    points = [pages.horizon_pos(d) for d in (0, 1, 7, 30, 60, 120, 400)]
    assert points == sorted(points)
    assert points[0] == 2.4 and points[-1] == 98.0
    assert pages.horizon_pos(30) > 30 / 120 * 100  # the first month takes more than a quarter of the line


def test_month_ticks_use_the_same_scale_as_the_dates() -> None:
    today = dt.date(2026, 11, 28)
    ticks = pages.month_ticks(today)
    assert [first for first, _ in ticks] == [
        dt.date(2026, 12, 1),
        dt.date(2027, 1, 1),
        dt.date(2027, 2, 1),
        dt.date(2027, 3, 1),
    ]
    assert all(pos == pages.horizon_pos((first - today).days) for first, pos in ticks)


def test_todo_line_prefers_a_key_change_then_the_first_sentence() -> None:
    assert pages.todo_line(SimpleNamespace(key_changes=["Cap at 50 a day"], summary="Long text.")) == "Cap at 50 a day"  # type: ignore[arg-type]
    assert pages.todo_line(SimpleNamespace(key_changes=[], summary="First thing. Second thing.")) == "First thing."  # type: ignore[arg-type]
    assert pages.todo_line(SimpleNamespace(key_changes=[], summary=None)) is None  # type: ignore[arg-type]


def test_kind_word_speaks_the_readers_language() -> None:
    base = {
        "is_fact_source": True,
        "doc_kind": pages.DocKind.CIRCULAR,
        "needs_review": False,
        "effective_date": None,
        "change_type": None,
    }
    kind = lambda **kw: pages.kind_word(SimpleNamespace(**{**base, **kw}))  # type: ignore[arg-type]  # noqa: E731
    assert kind(is_fact_source=False) == "News"
    assert kind(doc_kind=pages.DocKind.DRAFT) == "Open for comments"
    assert kind(needs_review=True) == "No date yet"
    assert kind(change_type=pages.ChangeType.EXTENSION) == "Deadline moved"
    assert kind() == "Circular"
