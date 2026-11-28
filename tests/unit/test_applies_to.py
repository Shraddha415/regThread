"""§5.3 applies-to rules (pure: the trigram step is an injected callback, F052)."""

from __future__ import annotations

import pytest

from regthreads.extract.rules import applies_to
from regthreads.extract.rules.applies_to import Vocab, extract_applies_to

VOCAB = Vocab.build(
    [
        ("SCB", "Scheduled Commercial Banks", ["commercial banks", "scheduled commercial banks"]),
        ("RRB", "Regional Rural Banks", ["regional rural banks", "rrbs"]),
        ("NBFC", "Non-Banking Financial Companies", ["nbfcs", "non-banking financial companies"]),
        ("PSO", "Payment System Operators", ["payment system operators", "psos"]),
        ("PPI_ISSUER", "Prepaid Payment Instrument Issuers", ["ppi issuers", "prepaid payment instrument issuers"]),
        ("AD_BANK", "Authorised Dealer Category-I banks", ["category-i authorised dealer banks"]),
        ("UCB", "Primary (Urban) Co-operative Banks", ["primary (urban) co-operative banks", "ucbs"]),
        ("PSP_BANK", "UPI PSP banks", ["psp banks"]),
    ]
)


def run(text: str, **kw: object) -> applies_to.AppliesToResult:
    return extract_applies_to(text, VOCAB, **kw)  # type: ignore[arg-type]


def test_to_dear_block_maps_every_phrase() -> None:
    result = run("To,\nAll Scheduled Commercial Banks\nAll Non-Banking Financial Companies\nDear Sir,\nbody")
    assert result.codes == ["SCB", "NBFC"]
    assert result.confidence == 0.90
    assert result.source == "addressee"
    assert result.raw == "All Scheduled Commercial Banks\nAll Non-Banking Financial Companies"


def test_split_on_and_slash_comma_semicolon_ampersand() -> None:
    result = run("To\nAll PSOs and PPI Issuers / NBFCs; commercial banks, RRBs & UCBs\nMadam/Sir")
    assert result.codes == ["PSO", "PPI_ISSUER", "NBFC", "SCB", "RRB", "UCB"]


def test_exclusions_go_to_their_own_list() -> None:
    result = run("To,\nAll Scheduled Commercial Banks (excluding Regional Rural Banks)\nDear Sir")
    assert result.codes == ["SCB"]
    assert result.exclusions == ["RRB"]


@pytest.mark.parametrize("word", ["excluding", "except", "other than"])
def test_each_exclusion_word(word: str) -> None:
    result = run(f"To,\nAll Commercial Banks ({word} Regional Rural Banks)\nDear Sir")
    assert result.exclusions == ["RRB"]


def test_including_parenthetical_adds_its_phrases() -> None:
    result = run("To,\nAll Scheduled Commercial Banks (including Regional Rural Banks and UCBs)\nDear Sir")
    assert result.codes == ["SCB", "RRB", "UCB"]


def test_parenthesis_that_belongs_to_the_name_survives() -> None:
    assert run("To,\nPrimary (Urban) Co-operative Banks\nDear Sir").codes == ["UCB"]


def test_longest_alias_contained_in_the_phrase() -> None:
    result = run("To,\nAll Scheduled Commercial Banks including Small Finance Banks\nDear Sir")
    assert result.codes == ["SCB"]


def test_unmapped_phrases_lower_the_confidence_and_are_kept() -> None:
    result = run("To,\nAll Commercial Banks\nAll Widget Makers\nAll Gadget Makers\nDear Sir")
    assert result.codes == ["SCB"]
    assert result.unmapped == ["widget makers", "gadget makers"]
    assert result.confidence == 0.40  # one of three mapped (< 50 %)
    result = run("To,\nAll Commercial Banks\nAll NBFCs\nAll Widget Makers\nDear Sir")
    assert result.confidence == 0.60  # two of three mapped


def test_no_block_means_ten_percent_and_nothing_mapped() -> None:
    result = run("A paragraph of prose with no addressee and no salutation at all.")
    assert (result.codes, result.confidence, result.raw, result.source) == ([], 0.10, None, None)


def test_prose_starting_with_to_is_not_an_addressee_line() -> None:
    result = run("To enable faster settlement the Bank has decided.\nDear Sir\nSomething.")
    assert result.raw is None


def test_rbi_feed_shape_has_no_to_line_and_the_block_sits_between_the_date_and_the_salutation() -> None:
    text = "RBI/2026-2027/269\nA.P. (DIR Series) Circular No. 22\n\nSeptember 23, 2026\n\nAll Category - I Authorised Dealer Banks\n\nMadam/Sir\n\nBody."
    result = run(text)
    assert result.codes == ["AD_BANK"]
    assert result.source == "header"
    assert result.raw == "All Category - I Authorised Dealer Banks"


def test_meant_for_from_the_index_wins_over_the_body() -> None:
    result = run("To,\nAll NBFCs\nDear Sir", meant_for="All Scheduled Commercial Banks")
    assert (result.codes, result.source) == (["SCB"], "index")


def test_empty_meant_for_means_unknown_not_everyone() -> None:
    """source-notes V3: the cell is often an unterminated `&nbsp;`; it must fall through to the body."""
    result = run("To,\nAll NBFCs\nDear Sir", meant_for="  \xa0 ")
    assert (result.codes, result.source) == (["NBFC"], "addressee")


def test_npci_all_members_uses_the_products_default_codes() -> None:
    result = run("To,\nAll Members, Unified Payment Interface\nDear Sir", default_applies_to=["PSP_BANK"])
    assert result.codes == ["PSP_BANK"]
    assert result.confidence == 0.90
    assert result.unmapped == []


def test_trigram_fallback_is_used_last_and_only_when_given() -> None:
    seen: list[str] = []

    def fuzzy(phrase: str) -> str | None:
        seen.append(phrase)
        return "NBFC" if "finance" in phrase else None

    result = run("To,\nAll Non Banking Finance Cos\nDear Sir", trigram=fuzzy)
    assert result.codes == ["NBFC"]
    assert seen == ["non banking finance cos"]
    assert run("To,\nAll Non Banking Finance Cos\nDear Sir").codes == []


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("All Scheduled Commercial Banks", "scheduled commercial banks"),
        ("The  Regional   Rural Banks.", "regional rural banks"),
        ("Category \u2013 I Authorised Dealer Banks", "category-i authorised dealer banks"),
        ("NBFC(s)", "nbfcs"),
        ("All the Banks", "banks"),
    ],
)
def test_normalise_phrase(phrase: str, expected: str) -> None:
    assert applies_to.normalise_phrase(phrase) == expected


@pytest.mark.parametrize(
    ("title", "codes"),
    [
        ("Reserve Bank of India (Payments Banks - Classification, Valuation) Second Amendment Directions, 2026", ["PSO"]),
        ("Reserve Bank of India (Commercial Banks \u2013 Minimum Capital Requirements) Directions, 2026", ["SCB"]),
        ("Reserve Bank of India (Rural Co-operative Banks\u2013 Know Your Customer) Amendment Directions", ["UCB"]),
    ],
)
def test_rbi_directions_name_who_they_bind_in_the_title_when_there_is_no_addressee_line(
    title: str, codes: list[str]
) -> None:
    """2025-26 "Directions" have no `To,` line; "(Payments Banks - ...)" in the title is the addressee."""
    vocab = Vocab.build(
        [
            ("PSO", "Payments Banks", ["payments banks"]),
            ("SCB", "Commercial banks", ["commercial banks"]),
            ("UCB", "Rural Co-operative Banks", ["rural co-operative banks"]),
        ]
    )
    result = extract_applies_to("RBI/2026-2027/1\nIn exercise of the powers conferred...", vocab, title=title)
    assert result.codes == codes
    assert (result.source, result.confidence) == ("title", 0.80)
    assert result.raw and result.raw.startswith("(title)")


def test_the_title_is_only_a_fallback_and_must_map_to_something() -> None:
    body = "RBI/2026-2027/1\nSeptember 23, 2026\nAll NBFCs\nMadam/Sir\nbody"
    assert run(body, title="Reserve Bank of India (Commercial Banks - X) Directions").codes == ["NBFC"]
    unknown = run("In exercise of powers.", title="Reserve Bank of India (All India Financial Institutions - X) Directions")
    assert (unknown.codes, unknown.confidence, unknown.source) == ([], 0.10, None)
    assert run("In exercise of powers.", title="Some other title").confidence == 0.10


# --------------------------------------------------------------------------- review §5.3: exclusions anywhere in a parenthesis
VOCAB_SFB = Vocab.build(
    [
        ("SCB", "Scheduled Commercial Banks", ["scheduled commercial banks"]),
        ("SFB", "Small Finance Banks", ["small finance banks"]),
        ("RRB", "Regional Rural Banks", ["regional rural banks", "rrbs"]),
        ("UCB", "Primary (Urban) Co-operative Banks", ["ucbs", "urban co-operative banks"]),
        ("NBFC", "Non-Banking Financial Companies", ["nbfcs"]),
    ]
)


@pytest.mark.parametrize(
    ("block", "codes", "exclusions"),
    [
        ("All Scheduled Commercial Banks (including Small Finance Banks and excluding Regional Rural Banks)",
         ["SCB", "SFB"], ["RRB"]),  # the reviewer's example
        ("All Scheduled Commercial Banks (including Small Finance Banks, but excluding Regional Rural Banks)",
         ["SCB", "SFB"], ["RRB"]),
        ("All Scheduled Commercial Banks (including Small Finance Banks but except Regional Rural Banks)",
         ["SCB", "SFB"], ["RRB"]),
        ("All Scheduled Commercial Banks (other than Regional Rural Banks and UCBs)", ["SCB"], ["RRB", "UCB"]),
        ("All Scheduled Commercial Banks (excluding Regional Rural Banks)", ["SCB"], ["RRB"]),  # the old, supported form
        ("All Scheduled Commercial Banks and NBFCs, but excluding Regional Rural Banks", ["SCB", "NBFC"], ["RRB"]),
        ("All NBFCs, except Urban Co-operative Banks", ["NBFC"], ["UCB"]),
        ("All Scheduled Commercial Banks (including Small Finance Banks)", ["SCB", "SFB"], []),
    ],
)
def test_an_exclusion_clause_is_found_wherever_it_sits(block: str, codes: list[str], exclusions: list[str]) -> None:
    result = extract_applies_to(f"To,\n{block}\nDear Sir", VOCAB_SFB)
    assert result.codes == codes and result.exclusions == exclusions
    assert not set(result.exclusions) & set(result.codes)  # an excluded entity is never also addressed
