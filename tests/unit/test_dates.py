"""§5.2 effective-date rules, with F039's two-phase classification."""

from __future__ import annotations

import datetime as dt

import pytest

from regthreads.extract.rules import dates

PUBLISHED = dt.date(2026, 9, 23)


def extract(text: str, doc_kind: str | None = "circular") -> dates.DateResult:
    return dates.extract_effective_date(text, published=PUBLISHED, doc_kind=doc_kind)


@pytest.mark.parametrize(
    "text",
    [
        "The directions shall come into force with immediate effect.",
        "This is effective immediately.",
        "The instructions shall come into effect immediately.",
        "Applicable from the date of this circular.",
        "These come into operation from the date of issue.",
    ],
)
def test_rule_1_immediate(text: str) -> None:
    result = extract(text)
    assert (result.kind, result.date, result.confidence) == ("immediate", PUBLISHED, 0.95)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("These instructions shall be effective from October 1, 2026.", dt.date(2026, 10, 1)),
        ("With effect from 1st April 2027, all PAs shall comply.", dt.date(2027, 4, 1)),
        ("w.e.f. 01.04.2027 the limit stands revised.", dt.date(2027, 4, 1)),
        ("Applicable from April 2027.", dt.date(2027, 4, 1)),  # month only -> the 1st (PREFER_DAY_OF_MONTH)
        ("The framework shall come into force on 15 January 2027.", dt.date(2027, 1, 15)),
        ("Effective 1 November 2026, banks must report daily.", dt.date(2026, 11, 1)),
    ],
)
def test_rule_2_explicit(text: str, expected: dt.date) -> None:
    result = extract(text)
    assert (result.kind, result.date, result.confidence) == ("explicit", expected, 0.90)
    assert result.entries[0]["is_deadline"] is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Banks must comply on or before March 31, 2027.", dt.date(2027, 3, 31)),
        ("Submit returns not later than 30 November 2026.", dt.date(2026, 11, 30)),
        ("Implementation latest by 31.12.2026.", dt.date(2026, 12, 31)),
    ],
)
def test_rule_3_deadline(text: str, expected: dt.date) -> None:
    result = extract(text)
    assert (result.kind, result.date, result.confidence) == ("explicit", expected, 0.75)
    assert result.entries[0]["is_deadline"] is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Comply within 30 days from the date of this circular.", PUBLISHED + dt.timedelta(days=30)),
        ("within two weeks of the date of issue", PUBLISHED + dt.timedelta(weeks=2)),
        ("within three months from the date of this circular", dt.date(2026, 12, 23)),
        ("within twelve months from the date of issuance", dt.date(2027, 9, 23)),
        ("within 1 months from the date of this circular", dt.date(2026, 10, 23)),
    ],
)
def test_rule_4_relative_beats_rule_1_s_substring(text: str, expected: dt.date) -> None:
    """"from the date of this circular" is inside the relative phrase; it must not read as *immediate*."""
    result = extract(text)
    assert (result.kind, result.date, result.confidence) == ("relative", expected, 0.70)


def test_rule_5_phased_by_two_distinct_dates() -> None:
    """F039: rule 5 was unreachable when the first match stopped the search."""
    result = extract("Phase I by 30 June 2027 and Phase II by 31 December 2027.")
    assert (result.kind, result.date, result.confidence) == ("phased", dt.date(2027, 6, 30), 0.60)
    assert [e["date"] for e in result.entries] == ["2027-06-30", "2027-12-31"]
    assert all(e["scope"] for e in result.entries)


def test_rule_5_phased_phrase_without_a_date() -> None:
    result = extract("The framework will be implemented in a phased manner.")
    assert (result.kind, result.date) == ("phased", None)


def test_the_same_date_twice_is_not_phased() -> None:
    result = extract("Effective from 1 April 2027. The rules apply with effect from 1 April 2027.")
    assert result.kind == "explicit"


def test_a_date_inside_a_citation_is_never_an_effective_date() -> None:
    result = extract("Reference is made to the Circular dated 11 December 2025. Nothing changes.")
    assert result.kind == "unknown"
    result = extract("Per RBI/2025-26/148 dated 11 December 2025, with effect from 1 April 2027 this applies.")
    assert result.date == dt.date(2027, 4, 1)


@pytest.mark.parametrize(
    "text",
    [
        "effective from 1 April 2019",  # more than 730 days before publication
        "effective from 1 April 2040",  # more than 1825 days after
    ],
)
def test_dates_outside_the_window_are_discarded(text: str) -> None:
    assert extract(text).kind == "unknown"


@pytest.mark.parametrize("kind", ["press_release", "exchange_filing", "company_pr", "article", "post", "order"])
def test_rule_6_not_applicable(kind: str) -> None:
    result = extract("The Reserve Bank held an auction today.", doc_kind=kind)
    assert (result.kind, result.date, result.confidence) == ("not_applicable", None, 0.90)


def test_rule_7_unknown() -> None:
    result = extract("Banks are advised to take note.", doc_kind="circular")
    assert (result.kind, result.date, result.confidence) == ("unknown", None, 0.20)


def test_dayfirst_numeric_dates() -> None:
    """§5.2 sets DATE_ORDER DMY: 01.04.2027 is 1 April, not January 4."""
    assert dates.parse_date("01.04.2027") == dt.date(2027, 4, 1)
    assert dates.parse_date("1st April, 2027") == dt.date(2027, 4, 1)
    assert dates.parse_date("April 1, 2027") == dt.date(2027, 4, 1)
    assert dates.parse_date("not a date") is None


def test_find_dates_returns_spans() -> None:
    found = dates.find_dates("Dated September 23, 2026 and later 1 October 2026.")
    assert [d for d, _, _ in found] == [dt.date(2026, 9, 23), dt.date(2026, 10, 1)]


def test_a_reference_number_does_not_contain_a_date() -> None:
    """`DOR.AML.REC.223/14.01.005/2026-27` has date-shaped runs; none of them is a date."""
    assert dates.find_dates("DOR.AML.REC.223/14.01.005/2026-27 and RBI/2026-2027/269") == []
    assert [d for d, _, _ in dates.find_dates("issued on 14.01.2026.")] == [dt.date(2026, 1, 14)]
    assert [d for d, _, _ in dates.find_dates("by 1/4/26 at the latest")] == [dt.date(2026, 4, 1)]


# --------------------------------------------------------------------------- review §5.2: relative dates without "within"
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The norms shall be implemented three months from the date of issue of this circular.", dt.date(2026, 12, 23)),
        ("Banks shall comply 30 days from the date of this circular.", dt.date(2026, 10, 23)),
        ("This takes effect after six months of its issue.", dt.date(2027, 3, 23)),
        ("Implementation shall be completed 2 weeks from the date of issuance.", dt.date(2026, 10, 7)),
        ("within 90 days from the date of this circular", dt.date(2026, 12, 22)),  # the old form still works
    ],
)
def test_a_relative_phrase_is_relative_even_without_within(text: str, expected: dt.date) -> None:
    result = extract(text)
    assert (result.kind, result.date, result.confidence) == ("relative", expected, 0.70)


def test_a_genuine_immediate_phrase_beside_other_text_is_still_immediate() -> None:
    result = extract("These instructions are effective with immediate effect. Reports are due within 3 months of the quarter.")
    assert (result.kind, result.date) == ("immediate", PUBLISHED)
