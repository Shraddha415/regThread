"""§5.4 change-type rules, with F049's confidence for the default."""

from __future__ import annotations

import pytest

from regthreads.extract.rules import change_type as ct


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Extension of timeline for implementation of tokenisation", "extension"),
        ("Deferral of the effective date", "extension"),
        ("Timeline extended till March 31, 2027", "extension"),
        ("Withdrawal of circular on wallets", "withdrawal"),
        ("Instructions stand withdrawn", "withdrawal"),
        ("Discontinuation of the scheme", "withdrawal"),
        ("Clarification on cash deposits", "clarification"),
        ("Frequently Asked Questions on UPI", "clarification"),
        ("FAQs on KYC", "clarification"),
        ("Reserve Bank of India (Payments Banks) Second Amendment Directions, 2026", "amendment"),
        ("Addendum to OC 95", "amendment"),
        ("Revised guidelines on penal charges", "amendment"),
        ("Review of risk weights", "amendment"),
        ("Novation of OTC Derivative Contracts", "new"),
    ],
)
def test_title_cues(title: str, expected: str) -> None:
    result = ct.extract_change_type(title, "")
    assert result.change_type == expected
    assert result.confidence == (0.80 if expected != "new" else 0.30)


def test_text_cues_are_weaker_than_title_cues() -> None:
    result = ct.extract_change_type("Digital lending", "This circular clarifies the earlier instructions on LSPs.")
    assert (result.change_type, result.confidence) == ("clarification", 0.60)


def test_only_the_first_1500_characters_of_text_count() -> None:
    far = "x " * 800 + "withdrawn"
    assert ct.extract_change_type("Plain title", far).change_type == "new"


def test_order_is_extension_then_withdrawal_then_clarification_then_amendment() -> None:
    assert ct.extract_change_type("Clarification and extension of timeline for the amended rule", "").change_type == "extension"
    assert ct.extract_change_type("Withdrawal and clarification of the amended rule", "").change_type == "withdrawal"
    assert ct.extract_change_type("Clarification on the amended rule", "").change_type == "clarification"


def test_the_default_is_new_at_thirty_percent() -> None:
    """F049: a default is not evidence, so a model verdict of >= 0.5 outranks it."""
    result = ct.extract_change_type("Guidelines on digital lending", "Banks are advised.")
    assert (result.change_type, result.confidence, result.cue) == ("new", 0.30, None)


def test_a_master_direction_is_new_even_if_its_body_says_revised() -> None:
    body = "This Master Direction consolidates and revised instructions."
    result = ct.extract_change_type("Master Direction on Digital Payment Security Controls", body, doc_kind="master_direction")
    assert (result.change_type, result.confidence) == ("new", 0.80)


def test_a_master_direction_titled_as_an_amendment_is_still_an_amendment() -> None:
    result = ct.extract_change_type("Master Direction - Amendment Directions, 2026", "", doc_kind="master_direction")
    assert result.change_type == "amendment"


def test_modifiers_are_the_four_that_need_a_target() -> None:
    assert {"amendment", "extension", "withdrawal", "clarification"} == ct.MODIFIERS
